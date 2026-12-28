# 🧠 Arquitectura: cómo funciona el agente, puntos débiles y líneas de trabajo

> Escrito el 27 de diciembre de 2026 a partir del código y del estado del clúster, con la versión v1.2.1.
> Las secciones 1 a 5 describen lo que hay. Las secciones 6 a 8 son una valoración y propuestas: **nada de lo propuesto está hecho**.

| Documento relacionado | Tema |
|---|---|
| [entorno.md](entorno.md) | Crear y destruir los objetos |
| [langgraph.md](langgraph.md) | Grafo, estado y herramientas en detalle |
| [acceso-bedrock.md](acceso-bedrock.md) | Credenciales y acceso al modelo |
| [red-cilium-dos-instancias.md](red-cilium-dos-instancias.md) | Red del clúster |
| [kustomize.md](kustomize.md) | Manifiestos |

## 1. Qué es

KubeCheck es un agente que diagnostica problemas de Kubernetes y los arregla **después de que una persona apruebe los cambios exactos**. También monta laboratorios de práctica con Helm.

Se basa en tres ideas:

1. **El modelo propone y el código ejecuta.** El modelo nunca modifica el clúster directamente.
2. **Nada se cambia sin aprobación.** No se puede desactivar por configuración.
3. **Los límites no dependen del modelo.** Aunque se equivoque o lo engañen, el servidor de Kubernetes rechaza lo que no está permitido.

## 2. Componentes

```text
 Navegador
    │  kubectl port-forward (sin login)
    ▼
┌─ namespace ai-agent ───────────────────────────────────────┐
│  Frontend (Next.js) ──► Backend (FastAPI + LangGraph)      │
│   interfaz y proxy          │          │         │         │
│                             ▼          │         │         │
│                         Postgres       │         │         │
│                                        │         │         │
│  CronJob ecr-refresh                   │         │         │
└────────────────────────────────────────┼─────────┼─────────┘
                                         ▼         ▼
                              API de Kubernetes   Amazon Bedrock
                              (cuenta ai-agent)   (rol IAM del nodo)
```

| Componente | Función | Si falla |
|---|---|---|
| Frontend | Muestra el chat y los planes. Reenvía las llamadas al backend | No se puede usar la interfaz; no se pierde nada |
| Backend | Ejecuta el agente | Se pierden las tareas en curso; se conservan las que esperan decisión |
| Postgres | Guarda sesiones e historial | El agente deja de funcionar |
| `ecr-refresh` | Renueva cada 8 horas el acceso a las imágenes | Los pods nuevos no podrían descargar su imagen pasadas 12 horas |
| Bedrock | Modelo Claude Opus 5.5 | No hay diagnósticos ni planes |

### Código del backend

| Fichero | Responsabilidad |
|---|---|
| `main.py` | API HTTP |
| `sessions.py` | Ejecuta el grafo en segundo plano y calcula el estado de cada sesión |
| `agent/graph.py`, `nodes.py` | Pasos, instrucciones para el modelo y decisiones de ruta |
| `agent/loop.py` | Conversación con el modelo dentro de cada paso |
| `tools/read.py` | Herramientas de lectura |
| `tools/write.py`, `helm.py` | Acciones de escritura y Helm |
| `tools/guards.py` | Reglas propias, además del RBAC |
| `infra/` | Bedrock, base de datos, métricas, coste y censura de credenciales |

## 3. Recorrido de una petición

Ejemplo: *«El pod web-pod no arranca. Arréglalo.»*

```text
 1. PETICIÓN       La interfaz la envía y consulta el estado cada 1,5 segundos
        ▼
 2. DIAGNÓSTICO    El modelo pide lecturas (estado, logs, eventos...) hasta dar con la causa
        ▼
    ¿Hay algo que cambiar? ── no ──► responde y termina
        ▼ sí                          (si hay varios problemas, el usuario elige)
 3. PLAN           El modelo escribe hasta 10 acciones concretas
        ▼
 4. VALIDACIÓN     El código comprueba argumentos, límites y hace un dry-run
        ▼          Si algo falla, el modelo corrige el plan
 5. APROBACIÓN  ⏸  El usuario ve las acciones exactas: aprobar, rechazar o pedir cambios
        ▼
 6. EJECUCIÓN      Se repite el dry-run y se ejecuta la lista. Para en el primer fallo
        ▼
 7. VERIFICACIÓN   Espera 15 segundos y vuelve a leer el clúster
        ▼
    ¿Funciona? ── sí ──► termina
        └── no ──► ofrece otro intento, con un plan y una aprobación nuevos (máximo 3)
```

El paso 6 **no usa el modelo**: ejecuta la lista aprobada tal cual.

### Datos reales

Medidos en el pod desde su último reinicio. Son muy pocas peticiones (4 diagnósticos y 2 arreglos): sirven de orientación, no como promedio.

| Paso | Veces | Duración media | Coste total estimado |
|---|---|---|---|
| Diagnóstico | 4 | 15 s | 0,51 $ |
| Plan | 2 | 26 s | 0,31 $ |
| Ejecución | 2 | 1 s | Sin modelo |
| Verificación | 2 | 23 s (incluye 15 s de espera) | 0,21 $ |

En total, 1,03 $ en 20 llamadas al modelo. Los dos arreglos funcionaron al primer intento.

## 4. Qué puede hacer

| Ámbito | Leer | Modificar |
|---|---|---|
| Todo el clúster | Casi todo, incluidos logs y ConfigMaps. **No** Secrets | Etiquetas de nodos no reservadas |
| `default` y `ai-agent-demo` | Igual | Workloads, Services, ConfigMaps, PVCs, Ingresses, NetworkPolicies y HPAs |
| `cka-*` de laboratorio | Igual, más las releases de Helm | Lo anterior, más Helm, Gateways, HTTPRoutes, ServiceAccounts, Roles y RoleBindings. Puede crear y borrar el namespace (ver 4.1) |
| `ai-agent` | Igual | Nada: no puede modificarse a sí mismo |

### 4.1 Permisos en los namespaces `cka-*` (v1.5.0)

Un namespace es de laboratorio si **su nombre empieza por `cka-`** y tiene la etiqueta **`kubecheck/lab=true`**. Los permisos se los da un RoleBinding `ai-agent-lab` en ese namespace.

| Recurso | Qué puede hacer el agente | Límite |
|---|---|---|
| Pods, Services, ConfigMaps, PVCs | Crear, modificar, borrar | |
| Deployments, StatefulSets, DaemonSets, Jobs, CronJobs | Crear, modificar, borrar | Sin contenedores privilegiados ni acceso al nodo |
| Ingresses, NetworkPolicies, HPAs | Crear, modificar, borrar | |
| Gateways, HTTPRoutes (v1.6.0) | Crear, modificar, borrar | Solo en laboratorios |
| ServiceAccounts | Crear, modificar, borrar | |
| Roles | Crear, modificar, borrar | Solo con permisos que el agente ya tiene ahí |
| RoleBindings | Crear, modificar, borrar | Solo hacia un Role (ver abajo). No puede tocar `ai-agent-lab` con sus herramientas |
| Secrets | Leer, crear, modificar, borrar (RBAC) | Solo puede **crear o modificar** los de releases de Helm |
| Workloads con `serviceAccountName` | Permitido, aunque la cuenta no exista | Solo en laboratorios |

**A quién puede vincular un Role:** a ServiceAccounts del mismo laboratorio o a usuarios cuyo nombre no empiece por `system:`. No a grupos, ni a cuentas de otro namespace, ni mediante un ClusterRole. La única excepción es `ai-agent-lab`, que el agente se asigna a sí mismo.

**Dónde está definido**

| Qué | Fichero |
|---|---|
| Permisos (`ai-agent-lab`, `ai-agent-lab-setup`) | `k8s/manifests/rbac.yaml` |
| Límites (`ai-agent-labs`, `ai-agent-guardrails`) | `k8s/platform/admission-policy.yaml` |
| Comprobaciones en el código | `agent-backend/app/tools/guards.py`, `write.py`, `kube.py` |

**Dar permisos a un namespace que ya existe**

Lo normal es que el agente cree el namespace. Para uno creado a mano, ejecuta como administrador, cambiando el nombre:

```bash
NS=cka-ejemplo
kubectl label namespace "$NS" kubecheck/lab=true pod-security.kubernetes.io/enforce=baseline
kubectl -n "$NS" create rolebinding ai-agent-lab \
  --clusterrole=ai-agent-lab --serviceaccount=ai-agent:ai-agent
kubectl auth can-i create roles -n "$NS" \
  --as=system:serviceaccount:ai-agent:ai-agent      # debe responder: yes
```

> ⚠️ Con esa etiqueta, el agente **puede borrar el namespace entero** (con tu aprobación), y `teardown.sh` lo borra. No la pongas en un namespace con contenido que quieras conservar.

**Quitar los permisos**

```bash
kubectl -n "$NS" delete rolebinding ai-agent-lab
kubectl label namespace "$NS" kubecheck/lab-
```

> 🔐 Un workload del laboratorio puede usar una cuenta con los permisos que tenga vinculados. Si vinculas a mano un Role o ClusterRole amplio en un laboratorio, el agente podría usarlo a través de un workload.

## 5. Capas de seguridad

| Capa | Qué impide | ¿Depende del modelo? |
|---|---|---|
| Instrucciones al modelo | Que obedezca órdenes escondidas en logs o manifiestos | Sí |
| Validación en el código | Namespaces, tipos y plantillas no permitidos | No |
| Aprobación humana | Cambios que nadie ha revisado | No |
| RBAC | Leer Secrets, tocar otros namespaces | No |
| Políticas de admisión | Contenedores privilegiados, acceso al nodo, laboratorios fuera de `cka-*` | No |
| Políticas de red | Que otros pods usen la interfaz, la API o la base de datos | No |
| Censura de credenciales | Que algunas credenciales lleguen al modelo | No, pero **no es completa** |

`scripts/security-test.sh` comprueba 33 de estos límites contra el clúster.

## 6. Puntos fuertes

- **Límites en el servidor**, no solo en el código o en las instrucciones.
- **Se ejecuta exactamente lo aprobado**, y cada aprobación sirve una sola vez.
- **Verifica el resultado** en lugar de dar por bueno que la API aceptó el cambio.
- **Resiste reinicios sin repetir cambios.**
- **Sin claves guardadas** para AWS.
- **Código pequeño:** unas 3.000 líneas, con tests del recorrido completo.

## 7. Puntos débiles

Gravedad: 🔴 resolver antes de cualquier uso compartido o real · 🟠 importante · 🟡 mejora.

### 7.1 Seguridad

| # | Gravedad | Problema | Consecuencia |
|---|---|---|---|
| S1 | 🔴 | **La interfaz no tiene login** | Quien llegue a ella puede aprobar cambios |
| S2 | 🔴 | **No se registra quién aprueba.** El log solo guarda el identificador del plan | No hay auditoría posible |
| S3 | 🔴 | **Un workload puede leer Secrets de su namespace.** Un plan aprobado podría montar un Secret y escribirlo en los logs, que el agente sí lee | Rodea la prohibición de leer Secrets. Hoy lo frenan un aviso en el plan, tu revisión y la censura parcial |
| S4 | 🟠 | **El historial es común.** Las últimas 10 peticiones se envían como contexto en cada diagnóstico, sin separar usuarios | Mezcla información entre personas |
| S5 | 🟠 | **Los datos del clúster van a Bedrock**, incluidos logs y ConfigMaps de todos los namespaces. La censura usa patrones y puede fallar | Posible fuga de datos sensibles |
| S6 | 🟠 | **No se limita qué imágenes puede usar un plan** | Se podría ejecutar una imagen no fiable |
| S7 | 🟠 | **La salida del backend por el puerto 443 está abierta a cualquier destino** | Más opciones de fuga si se compromete |
| S8 | 🟡 | El rol IAM es del nodo. La política de Cilium lo protege, pero no cubre los pods con red del host | Protección indirecta |
| S9 | 🟡 | La inyección de instrucciones en logs se mitiga, pero **no hay tests que lo midan** | Se desconoce su eficacia real |

### 7.2 Fiabilidad

| # | Gravedad | Problema | Consecuencia |
|---|---|---|---|
| F1 | 🟠 | **Una sola réplica del backend**, porque el progreso y los bloqueos están en memoria | Un reinicio corta el trabajo en curso |
| F2 | 🟠 | **Postgres sin copias automáticas**, en el disco de un único nodo | Si se pierde el nodo, se pierde el historial |
| F3 | 🟠 | **No hay vuelta atrás automática.** Si falla la acción 3 de 5, las dos primeras quedan aplicadas | Estados a medias |
| F4 | 🟠 | **El plan no comprueba si el objeto cambió** desde el diagnóstico. El segundo dry-run solo detecta que ya no sea válido | Puede pisar un cambio hecho por otra persona |
| F5 | 🟡 | **La verificación espera 15 segundos fijos** | Se queda corta en arranques lentos y sobra en los rápidos |
| F6 | 🟡 | Cancelar una tarea en marcha se muestra como error | Confunde al usuario |
| F7 | 🟡 | En un namespace creado en el mismo plan, los objetos **no pasan el dry-run del servidor** | Algún error aparece ya al aplicar |

### 7.3 Operación y coste

| # | Gravedad | Problema | Consecuencia |
|---|---|---|---|
| O1 | 🟠 | **Las métricas existen, pero nadie las recoge.** No hay Prometheus, y la política de red solo deja entrar al frontend | Sin alertas ni histórico |
| O2 | 🟠 | **No hay límite de gasto ni de peticiones** | Un uso intenso aumenta el coste sin freno |
| O3 | 🟠 | El coste acumulado está en memoria | Se pone a cero en cada reinicio |
| O4 | 🟡 | Nada borra las sesiones antiguas | La base de datos crece sin fin |
| O5 | 🟡 | Los laboratorios no caducan ni tienen cuotas de CPU y memoria | Pueden agotar el nodo si se olvidan |

### 7.4 Calidad y desarrollo

| # | Gravedad | Problema | Consecuencia |
|---|---|---|---|
| C1 | 🟠 | **No se mide la calidad del diagnóstico.** Solo hay dos casos completos, en `smoke-test.sh` | No se sabe si un cambio de modelo o de instrucciones mejora o empeora |
| C2 | 🟠 | **No hay integración continua.** Los tests se ejecutan a mano o al construir | Se puede subir código roto a `main` |
| C3 | 🟠 | **El clúster simulado de los tests es muy simple** | Ocultó que `apply_manifest` fallaba siempre, hasta la v1.2.1 |
| C4 | 🟡 | Los laboratorios con Helm no tienen una prueba contra un clúster real en el repositorio | Una regresión pasaría inadvertida |
| C5 | 🟡 | La interfaz no tiene tests | Los fallos se descubren a mano |
| C6 | 🟡 | Hay valores fijos: región, nombre del nodo `worker`, identificadores de AWS | Cuesta llevarlo a otro clúster |

### 7.5 Límites del enfoque

- **Es reactivo:** solo actúa cuando alguien pregunta.
- **Ve el presente, no la evolución.** No consulta métricas históricas, y los eventos duran alrededor de una hora.
- **Puede equivocarse con seguridad aparente.** La aprobación solo protege si quien aprueba entiende el plan.
- **Los cambios se hacen en el clúster, no en Git.** Con GitOps, la herramienta podría revertirlos.

## 8. Líneas de trabajo

Esfuerzo relativo entre tareas: bajo, medio o alto.

### Fase 1: lo imprescindible antes de compartirlo

| Trabajo | Resuelve | Esfuerzo |
|---|---|---|
| Login en la interfaz (OIDC, por ejemplo con `oauth2-proxy`) y TLS | S1 | Medio |
| Guardar en una tabla quién aprobó, qué plan y qué resultado tuvo | S2 | Bajo, una vez hecho el login |
| Impedir en la política de admisión que el agente añada referencias a Secrets, salvo las que ya existían | S3 | Medio |
| Integración continua: tests, análisis de estilo y validación de manifiestos | C2 | Bajo |
| Copia diaria de Postgres fuera del nodo | F2 | Bajo |

### Fase 2: confianza en el resultado

| Trabajo | Resuelve | Esfuerzo |
|---|---|---|
| **Batería de evaluación:** 20 o 30 fallos conocidos con su causa, y medir acierto, coste y tiempo | C1 | Medio |
| Casos con instrucciones maliciosas en logs y anotaciones, dentro de esa batería | S9 | Bajo |
| Tests contra un clúster temporal (`kind`), incluidos los laboratorios | C3, C4 | Medio |
| Guardar la versión de cada objeto al planificar y rechazar el plan si cambió | F4 | Bajo |
| Verificar esperando a que termine el despliegue, con un máximo | F5 | Bajo |
| Guardar el estado previo y ofrecer un plan para deshacer, también con aprobación | F3 | Medio |

### Fase 3: operación

| Trabajo | Resuelve | Esfuerzo |
|---|---|---|
| Prometheus, un panel y alertas. Requiere abrir la política de red a su namespace | O1 | Medio |
| Límite de gasto diario y de peticiones, con el coste guardado en Postgres | O2, O3 | Bajo |
| Borrado de sesiones pasados unos días | O4 | Bajo |
| Cuotas y caducidad en los laboratorios `cka-*` | O5 | Bajo |
| Lista de registros de imágenes permitidos, en la política de admisión | S6 | Bajo |
| Limitar la salida del backend a los destinos necesarios (por nombre, con Cilium, o con VPC endpoints) | S7 | Medio |
| Progreso y bloqueos en Postgres, para tener varias réplicas | F1 | Alto |

### Fase 4: nuevas capacidades

| Línea | Qué aporta | Depende de |
|---|---|---|
| **Métricas históricas** como herramienta de lectura | Diagnosticar memoria, CPU y tendencias | Prometheus |
| **Modo GitOps:** proponer un *pull request* en vez de cambiar el clúster | Revisión e historial en Git | Acceso limitado a un repositorio |
| **Modo proactivo:** diagnosticar al saltar una alerta | Informe listo cuando llega la persona | Alertas y límite de gasto |
| **Avisos y aprobación por chat** | Respuesta más rápida | Login y auditoría |
| **Base de conocimiento** con incidentes y guías propias | Diagnósticos adaptados al entorno | Batería de evaluación |
| **Laboratorios CKA completos:** catálogo de escenarios, enunciado y corrección automática | Uso formativo | Cuotas y caducidad |
| **Modelos distintos por paso** | Menos coste, por ejemplo al verificar | Batería de evaluación |
| **Varios clústeres** | Un agente para todos | Rediseñar permisos y credenciales |

> 🚨 **No recomendado por ahora: aplicar cambios sin aprobación.** Antes harían falta la batería de evaluación, la auditoría y la vuelta atrás. Incluso entonces, solo para acciones reversibles y muy acotadas.

## 9. Por dónde empezar

Si solo se pudieran hacer cinco cosas, en este orden:

1. **Login y registro de aprobaciones** (S1, S2). Sin esto, no debe usarlo más de una persona.
2. **Cerrar la vía de acceso a Secrets** (S3). Es el hueco más claro en la garantía principal.
3. **Integración continua** (C2). Cuesta poco y protege todo lo demás.
4. **Batería de evaluación** (C1). Permite cambiar de modelo o de instrucciones con datos.
5. **Límite de gasto** (O2). Necesario antes de automatizar nada.

## 10. Conclusión

La base es sólida para una PoC: la separación entre proponer y ejecutar, y los límites en el servidor, son decisiones que conviene mantener. **Hoy es adecuado para una persona, en un clúster de pruebas y con acceso por `port-forward`.** Para un equipo o un entorno real faltan, sobre todo, identidad, auditoría y una forma de medir si acierta.
