# 🔑 Cómo accede el agente a Amazon Bedrock

> Estado comprobado en el clúster el 27 de diciembre de 2026, con la versión v1.1.0.
> Los identificadores reales aparecen como `<cuenta>`, `<instancia-worker>`, etc.

## 1. Resumen

El backend llama a Claude Opus 5.5 en Bedrock **sin ninguna clave guardada**. Usa credenciales temporales del rol IAM de la instancia EC2 `worker`, que AWS renueva automáticamente.

Para que una llamada funcione tienen que cumplirse estas seis condiciones:

| # | Condición | Dónde se configura |
|---|---|---|
| 1 | La cuenta tiene acceso al modelo | Consola de Bedrock |
| 2 | El rol `ai-agent-node` permite invocar ese modelo | `scripts/aws-setup.sh` |
| 3 | El rol está asociado a la instancia `worker` | `scripts/aws-setup.sh` |
| 4 | El pod puede obtener las credenciales del rol | `scripts/cluster-prep.sh` (límite de saltos) |
| 5 | Las políticas de red dejan salir al pod | `k8s/manifests/networkpolicy.yaml` |
| 6 | El pod resuelve el nombre de Bedrock | `scripts/cluster-prep.sh` (CoreDNS) |

## 2. Recorrido completo

```text
 Pod ai-agent-backend (nodo worker)
   │
   │ 1. PUT http://169.254.169.254/latest/api/token       → token de sesión IMDSv2
   │ 2. GET .../iam/security-credentials/                 → "ai-agent-node"
   │ 3. GET .../iam/security-credentials/ai-agent-node    → clave, secreto, token, caducidad
   │
   │ 4. DNS: bedrock-runtime.eu-west-1.amazonaws.com
   │      pod → CoreDNS → 169.254.169.253 (DNS de AWS)    → IP pública
   │
   │ 5. HTTPS 443, petición Converse firmada con SigV4
   ▼
 NAT Gateway ──► Endpoint de Bedrock en eu-west-1
                   │ 6. IAM autoriza el rol y el modelo
                   │ 7. El perfil EU elige una región europea
                   ▼
                 Claude Opus 5.5 ──► respuesta y uso de tokens
```

Las credenciales se guardan en la memoria del proceso. Los pasos 1 a 3 solo se repiten cuando están cerca de caducar.

## 3. Identidad: de dónde salen las credenciales

### 3.1 El rol IAM

| Elemento | Valor |
|---|---|
| Rol | `ai-agent-node` |
| Quién puede asumirlo | Solo el servicio EC2 (`ec2.amazonaws.com`) |
| Perfil de instancia | `ai-agent-node`, asociado a `worker` |
| Política | Una política en línea llamada `ai-agent`. No tiene políticas gestionadas. |

El script se detiene si `worker` ya tiene otro perfil de instancia; nunca lo sustituye.

### 3.2 Los permisos

```json
{
  "Sid": "InvokeAgentModel",
  "Effect": "Allow",
  "Action": ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"],
  "Resource": [
    "arn:aws:bedrock:eu-central-1::foundation-model/anthropic.claude-opus-5-5",
    "arn:aws:bedrock:eu-north-1::foundation-model/anthropic.claude-opus-5-5",
    "arn:aws:bedrock:eu-south-1::foundation-model/anthropic.claude-opus-5-5",
    "arn:aws:bedrock:eu-south-2::foundation-model/anthropic.claude-opus-5-5",
    "arn:aws:bedrock:eu-west-1::foundation-model/anthropic.claude-opus-5-5",
    "arn:aws:bedrock:eu-west-3::foundation-model/anthropic.claude-opus-5-5",
    "arn:aws:bedrock:eu-west-1:<cuenta>:inference-profile/eu.anthropic.claude-opus-5-5"
  ]
}
```

- **Hay dos tipos de recurso.** Se autoriza el perfil de inferencia y también el modelo en cada región a la que ese perfil puede enviar la petición.
- **No existe un permiso `bedrock:Converse`.** La API Converse se autoriza con `bedrock:InvokeModel`.
- **`InvokeModelWithResponseStream` no se usa hoy.** El código no emplea streaming, así que se podría quitar.
- El rol también permite descargar las dos imágenes de ECR (`EcrLogin` y `EcrPull`). No tiene ningún otro permiso.

### 3.3 Cómo encuentra boto3 las credenciales

`boto3.Session()` se crea sin claves y busca en varios sitios: variables de entorno, ficheros de configuración y, al final, el servicio de metadatos de EC2 (IMDS). En el pod no hay nada en los primeros, así que usa IMDS.

Comprobado dentro del pod:

| Dato | Valor |
|---|---|
| Método usado por boto3 | `iam-role` |
| Identidad | `assumed-role/ai-agent-node/<instancia-worker>` |
| Tipo de clave | Temporal (empieza por `ASIA`) |
| Validez observada | Unas 6 horas |
| Variables `AWS_*` en el pod | Solo `AWS_REGION` |

boto3 renueva las credenciales antes de que caduquen, sin reiniciar el pod.

### 3.4 IMDSv2 y el límite de saltos

La instancia exige IMDSv2 (`HttpTokens: required`), así que una petición sin token recibe un `401`. La respuesta que entrega el token lleva un límite de saltos de red. Con Cilium, el valor 2 no bastaba y ahora es **3**. El motivo está en [red-cilium-dos-instancias.md](red-cilium-dos-instancias.md).

### 3.5 Quién puede usar el rol

Un rol de instancia es de **todo el nodo**, no de un pod. Dos capas de red reducen quién llega a las credenciales:

| Origen | ¿Llega a IMDS? | Motivo |
|---|---|---|
| Pod `ai-agent-backend` | ✅ Sí | Permitido por `allow-cloud-apis` |
| Pod `ecr-refresh` | ✅ Sí | La misma política; lo necesita para ECR |
| Frontend y Postgres | ❌ No | `default-deny` en el namespace `ai-agent` |
| Pods de otros namespaces | ❌ No | Política de Cilium `deny-ec2-metadata` |
| Pods con `hostNetwork` | ⚠️ Sí | Las políticas de Cilium para pods no los cubren |
| Procesos del propio nodo | ⚠️ Sí | Están fuera de Kubernetes |

> 🚨 Quien pueda crear pods `hostNetwork`, o pods con la etiqueta `app: ai-agent-backend` en `ai-agent`, puede usar el rol. El agente no puede hacer ninguna de las dos cosas: RBAC no le deja escribir en `ai-agent` y la política de admisión le prohíbe `hostNetwork`.

`cluster-prep.sh` aplica primero la política que bloquea IMDS y solo después sube el límite de saltos. Así, los demás pods nunca llegan a tener acceso.

## 4. Red: cómo llega la petición

### 4.1 Políticas de red del backend

Por defecto, en `ai-agent` está todo bloqueado. El backend solo puede salir a:

| Destino | Puerto | Para qué |
|---|---|---|
| CoreDNS (`kube-system`) | 53 UDP y TCP | Resolver nombres |
| Cualquier dirección | 443 TCP | Bedrock y otras API de AWS |
| Cualquier dirección | 6443 TCP | API de Kubernetes |
| `169.254.169.254` | 80 TCP | Credenciales del rol |
| Postgres | 5432 TCP | Sesiones e historial |

> ⚠️ El puerto 443 está abierto a cualquier destino, porque las IP de Bedrock cambian. No es un filtro por dominio.

### 4.2 Salida a internet

- El endpoint es `https://bedrock-runtime.eu-west-1.amazonaws.com`.
- La subred de `worker` es privada y sale por un **NAT Gateway**.
- **No hay un VPC endpoint para Bedrock.** Los que existen en la región son de S3.
- El tráfico va cifrado. CloudTrail registra TLS 1.3 en las llamadas del agente.

## 5. Modelo y región

### 5.1 Por qué el identificador empieza por `eu.`

| Identificador | Qué es | Resultado probado |
|---|---|---|
| `eu.anthropic.claude-opus-5-5` | Perfil de inferencia europeo | ✅ Funciona |
| `anthropic.claude-opus-5-5` | Modelo directo | ❌ `ValidationException`: exige un perfil de inferencia |
| `eu.anthropic.claude-haiku-5-5` | Otro modelo | ❌ `AccessDeniedException`: el rol no lo permite |

### 5.2 Dónde se procesan los datos

La llamada siempre entra por Irlanda (`eu-west-1`), pero el perfil puede procesarla en cualquiera de estas regiones: `eu-central-1`, `eu-north-1`, `eu-south-1`, `eu-south-2`, `eu-west-1` o `eu-west-3`.

> 🌍 **Esto ocurre de verdad.** CloudTrail muestra al menos una llamada del agente con `inferenceRegion: eu-north-1` (Estocolmo). Si tus normas exigen que los datos no salgan de Irlanda, este perfil no las cumple.

### 5.3 Acceso de la cuenta al modelo

Es independiente de IAM. Comprobado: acuerdo `AVAILABLE`, autorización `AUTHORIZED` y perfil `ACTIVE`.

## 6. La llamada en el código

Todo pasa por una única función, `converse()`, en `agent-backend/app/infra/bedrock.py`.

### 6.1 Cliente

| Ajuste | Valor | Efecto |
|---|---|---|
| Servicio | `bedrock-runtime` | API de inferencia |
| Región | `AWS_REGION` | `eu-west-1` |
| `connect_timeout` | 5 s | Falla rápido si no hay red |
| `read_timeout` | 300 s | Deja tiempo para respuestas largas |
| `retries` | `adaptive`, `max_attempts` 4 | Reintenta errores temporales y baja el ritmo si AWS limita |

### 6.2 Petición

```python
bedrock_client.converse(
    modelId=MODEL_ID,
    system=[{"text": system}, _CACHE],
    messages=[*messages[:-1], last],
    toolConfig={"tools": [*tool_specs, _CACHE]},
    inferenceConfig={"maxTokens": MAX_TOKENS},
    additionalModelRequestFields={"thinking": {"type": "adaptive"}, "output_config": {"effort": EFFORT}},
)
```

- **Razonamiento:** `adaptive` deja que el modelo decida cuánto pensar. `MODEL_EFFORT` orienta ese esfuerzo.
- **Caché:** hay tres puntos de caché: herramientas, instrucciones y último mensaje. Las vueltas siguientes reutilizan lo anterior a un precio menor.
- **Historial:** los mensajes solo se añaden, nunca se editan. Los bloques de razonamiento dejan de ser válidos si cambia algo anterior.
- **Sin streaming:** la respuesta llega completa. El progreso que ves en la interfaz son los pasos del agente.

### 6.3 Cuándo se llama

| Fase | Qué hace el modelo | Llamadas |
|---|---|---|
| `diagnosis` | Pide lecturas del clúster hasta hallar la causa | Hasta 20 vueltas |
| `planning` | Prepara el plan exacto | Hasta 20 vueltas |
| `verification` | Comprueba el resultado | Hasta 20 vueltas |

**Aplicar un plan aprobado no llama a Bedrock.** El código ejecuta exactamente las acciones que aprobaste.

### 6.4 Respuestas y errores

| Situación | Qué hace el agente |
|---|---|
| `tool_use` | Ejecuta las lecturas pedidas y continúa |
| `end_turn` sin entregar el resultado | Le pide que termine |
| `max_tokens` | Avisa de que faltó espacio de salida |
| `refusal` | Avisa de que el modelo rechazó la petición |
| Error de AWS tras los reintentos | Muestra un error genérico; el detalle queda en los logs |

## 7. Qué datos se envían a Bedrock

**Se envía:**

- Tu petición y un resumen de peticiones anteriores
- Las instrucciones del agente y la descripción de sus herramientas
- Lo que leen las herramientas: estados, eventos, logs y manifiestos
- El diagnóstico, los planes, tus indicaciones y los resultados

**Protecciones:**

- El agente no tiene permiso para leer Secrets.
- `sanitize.py` oculta patrones conocidos: claves privadas, claves de AWS, JWT, tokens y contraseñas.
- Cada resultado se recorta a 16 000 caracteres.
- Los datos del clúster van marcados como `<cluster_data>`, para que el modelo los trate como información y no como órdenes.

> ⚠️ La ocultación solo se aplica a los resultados de las herramientas, **no a lo que tú escribes**. No pegues contraseñas en el chat. Tampoco reconoce todos los formatos de secreto.

## 8. Configuración

| Variable | Valor | Dónde |
|---|---|---|
| `AWS_REGION` | `eu-west-1` | ConfigMap |
| `MODEL_ID` | `eu.anthropic.claude-opus-5-5` | ConfigMap |
| `MODEL_EFFORT` | `medium` | ConfigMap |
| `MODEL_MAX_TOKENS` | `16000` | Valor por defecto en el código |
| `MODEL_PRICE_*_PER_1M` | 4,40 entrada / 22,00 salida / 0,22 lectura de caché / 5,50 escritura de caché (USD) | ConfigMap |

Los precios solo sirven para la estimación de la interfaz; la factura la calcula AWS.

### Cambiar de modelo

1. Comprueba que la cuenta tiene acceso al modelo y mira a qué regiones enruta su perfil.
2. Cambia `MODEL_NAME` y `MODEL_REGIONS` en `scripts/config.env`.
3. Actualiza los permisos: `./scripts/aws-setup.sh iam`
4. Cambia `MODEL_ID` y los precios en `k8s/manifests/configmap.yaml`.
5. Aplica y reinicia:

```bash
./scripts/deploy.sh
kubectl -n ai-agent rollout restart deploy/ai-agent-backend
```

> 💡 Si solo cambias el ConfigMap, obtendrás `AccessDeniedException`: el rol está limitado a un modelo. El nuevo modelo también debe admitir `thinking` y `effort`; si no, hay que adaptar `bedrock.py`.

## 9. Auditoría y coste

| Qué | Dónde |
|---|---|
| Quién llamó, cuándo, qué modelo y en qué región se procesó | CloudTrail, evento `Converse` |
| Tokens y coste estimado desde el último arranque | `GET /api/usage` y la interfaz |
| Tokens por fase, para Prometheus | Métrica `agent_llm_tokens_total` en `/metrics/` |
| Texto de peticiones y respuestas | No se guarda: el registro de invocaciones de Bedrock está desactivado en `eu-west-1` |

Al consultar CloudTrail no apareció ningún trail configurado en la cuenta, así que solo queda el historial de eventos de 90 días.

```bash
aws cloudtrail lookup-events --region eu-west-1 --max-results 5 \
  --lookup-attributes AttributeKey=EventName,AttributeValue=Converse \
  --query 'Events[].CloudTrailEvent' --output text
```

### 9.1 Llamadas al modelo en CloudWatch

Muestra las llamadas de las últimas 24 horas, agrupadas por hora. Solo lee datos y necesita permiso `cloudwatch:GetMetricStatistics`.

```bash
aws cloudwatch get-metric-statistics --region eu-west-1 \
  --namespace AWS/Bedrock --metric-name Invocations \
  --dimensions Name=ModelId,Value=eu.anthropic.claude-opus-5-5 \
  --start-time "$(date -u -d '24 hours ago' +%FT%TZ)" --end-time "$(date -u +%FT%TZ)" \
  --period 3600 --statistics Sum \
  --query 'sort_by(Datapoints,&Timestamp)[].[Timestamp,Sum]' --output table
```

- Cuenta **todas** las llamadas de la cuenta a ese perfil de inferencia en `eu-west-1`, no solo las del agente.
- Sin filas significa que no hubo llamadas en ese periodo.
- En la consola: CloudWatch → Métricas → `AWS/Bedrock`, región `eu-west-1`.
- Para ver tokens, cambia `Invocations` por `InputTokenCount` u `OutputTokenCount`.

### 9.2 Cómo interpretar las invocaciones

Una **invocación** es **una llamada del agente al modelo**: el backend envía texto y Claude responde. **No equivale a una pregunta del usuario.**

**Ejemplo de salida** (27 de diciembre, con `--output json`):

```json
{
  "Label": "Invocations",
  "Datapoints": [
    {"Timestamp": "2026-12-27T09:56:00Z", "Sum": 69.0, "Unit": "Count"},
    {"Timestamp": "2026-12-27T08:56:00Z", "Sum": 58.0, "Unit": "Count"},
    {"Timestamp": "2026-12-27T10:56:00Z", "Sum": 20.0, "Unit": "Count"}
  ]
}
```

| Campo | Significado |
|---|---|
| `Timestamp` | **Inicio** del bloque de tiempo, en UTC |
| `Sum` | Llamadas en ese bloque |
| `--period 3600` | Tamaño del bloque: una hora |

| Bloque (UTC) | Llamadas |
|---|---|
| 08:56 – 09:56 | 58 |
| 09:56 – 10:56 | 69 |
| 10:56 – 11:56 | 20 |
| **Total** | **147** |

- AWS no devuelve los datos ordenados.
- Las horas sin llamadas no aparecen.
- Los bloques se cuentan desde `--start-time`. Si repites el comando más tarde, el reparto por bloques puede cambiar. Unos minutos antes, las mismas 147 llamadas salían como 36, 91 y 20.

#### Ejemplo: por qué una pregunta son varias llamadas

El agente trabaja en bucle. Para *«el pod web-pod no arranca»*, el recorrido podría ser:

```text
 Llamada 1  Claude pide el estado del pod      ──► el agente lo lee
 Llamada 2  Claude pide los eventos            ──► el agente los lee
 Llamada 3  Claude entrega el diagnóstico
 Llamada 4  Claude prepara el plan             ──► tú apruebas y el agente lo ejecuta (sin modelo)
 Llamada 5  Claude vuelve a leer el pod        ──► el agente lo lee
 Llamada 6  Claude confirma que funciona
```

El número real depende de cuánto tenga que investigar (máximo 20 turnos por fase).

Medición real desde el último reinicio del backend, con 20 llamadas:

| Fase | Veces | Llamadas |
|---|---|---|
| Diagnóstico | 4 | 11 |
| Plan | 2 | 4 |
| Verificación | 2 | 5 |

#### Ejemplo: tokens y coste

El coste depende de los **tokens**, no del número de llamadas. Para ver el total de las últimas 24 horas:

```bash
for m in Invocations InputTokenCount OutputTokenCount CacheReadInputTokenCount CacheWriteInputTokenCount; do
  echo "$m: $(aws cloudwatch get-metric-statistics --region eu-west-1 --namespace AWS/Bedrock \
    --metric-name "$m" --dimensions Name=ModelId,Value=eu.anthropic.claude-opus-5-5 \
    --start-time "$(date -u -d '24 hours ago' +%FT%TZ)" --end-time "$(date -u +%FT%TZ)" \
    --period 86400 --statistics Sum --query 'sum(Datapoints[].Sum)' --output text)"
done
```

Resultado del 27 de diciembre, con los precios de `k8s/manifests/configmap.yaml` (USD por millón de tokens):

| Métrica | Qué es | Tokens | Precio | Coste estimado |
|---|---|---|---|---|
| `InputTokenCount` | Entrada sin caché | 440 | 4,40 | 0,00 $ |
| `OutputTokenCount` | Respuesta del modelo | 53.846 | 22,00 | 1,18 $ |
| `CacheReadInputTokenCount` | Entrada reutilizada de la caché | 1.528.259 | 0,22 | 0,34 $ |
| `CacheWriteInputTokenCount` | Entrada guardada en la caché | 449.355 | 5,50 | 2,47 $ |
| **Total** | | | | **3,99 $** |

Son unos 0,03 $ por llamada de media. Es una estimación: la cifra que vale es la de la factura de AWS.

> 💡 Casi toda la entrada pasa por la caché de prompts. Leerla cuesta 20 veces menos que enviarla sin caché.

#### Lo que no dicen estas métricas

- **Quién llamó:** incluyen todo lo que use ese modelo en la cuenta y región. Para saberlo, usa CloudTrail (comando anterior a 9.1).
- **Qué se preguntó:** el texto no se guarda en CloudWatch.

## 10. Comprobar que funciona

**Identidad del pod**

```bash
kubectl -n ai-agent exec deploy/ai-agent-backend -- python -c "
import boto3
print(boto3.Session().get_credentials().method)
print(boto3.client('sts', region_name='eu-west-1').get_caller_identity()['Arn'])"
```

Debe mostrar `iam-role` y un ARN con `assumed-role/ai-agent-node/`.

**Llamada real** (cuesta una fracción de céntimo)

```bash
kubectl -n ai-agent exec deploy/ai-agent-backend -- python -c "
import boto3, os
r = boto3.client('bedrock-runtime', region_name=os.environ['AWS_REGION']).converse(
    modelId=os.environ['MODEL_ID'],
    messages=[{'role': 'user', 'content': [{'text': 'Say ok'}]}],
    inferenceConfig={'maxTokens': 64})
print(r['ResponseMetadata']['HTTPStatusCode'], r['usage'])"
```

> 💡 `/readyz` comprueba que haya credenciales de AWS, pero **no llama al modelo**. El backend puede aparecer como sano aunque Bedrock rechace las peticiones.

## 11. Resolución de problemas

| Error | Causa probable | Qué revisar |
|---|---|---|
| `NoCredentialsError` | El pod no llega a IMDS | Límite de saltos (3), perfil de instancia, `allow-cloud-apis` |
| `AccessDeniedException` | El rol no cubre ese modelo o región | Política `ai-agent`, `MODEL_REGIONS`; acceso de la cuenta |
| `ValidationException` sobre *on-demand throughput* | Falta el prefijo `eu.` | `MODEL_ID` |
| `EndpointConnectionError` | Fallo de DNS o de salida | CoreDNS, NAT Gateway |
| `ConnectTimeoutError` | El puerto 443 no sale | Políticas de red, rutas |
| `ThrottlingException` | Cuota superada | Cuotas de Bedrock en la cuenta |
| Falla solo tras mover el pod | Está en un nodo sin el rol | `kubectl -n ai-agent get pods -o wide` |

```bash
kubectl -n ai-agent logs deploy/ai-agent-backend --tail=100
```

> ⚠️ El Deployment **no fija** el pod a `worker`. Hoy siempre cae ahí porque `cp` no admite cargas normales. Si añades nodos, necesitarán el mismo rol y límite de saltos, o tendrás que fijar el pod con un `nodeSelector`.

## 12. Mejoras para producción

| Mejora | Qué aporta |
|---|---|
| **Identidad por pod** | El permiso sería solo del backend, no del nodo entero |
| **VPC endpoint de Bedrock** | El tráfico no saldría por el NAT y se podría restringir con una política |
| **Trail de CloudTrail** | Conserva la auditoría más de 90 días |
| **Quitar `InvokeModelWithResponseStream`** | Elimina un permiso que no se usa |
| **Alerta de presupuesto** | Avisa si el gasto se dispara; el agente no tiene límite propio |

Sobre la identidad por pod: **EKS Pod Identity solo existe en EKS**, y este clúster es kubeadm. Aquí las opciones son IRSA autogestionado, que requiere publicar un emisor OIDC accesible para AWS, o IAM Roles Anywhere con certificados.

## 13. Retirar el acceso

`./scripts/teardown.sh` elimina el agente completo, incluidos el rol y su asociación con la instancia. Para cortar **solo** Bedrock de inmediato:

```bash
aws iam delete-role-policy --role-name ai-agent-node --policy-name ai-agent
```

Esto también corta las descargas de ECR. Se restaura con `./scripts/aws-setup.sh iam`.
