# 🔭 Observabilidad del agente: qué existe, puntos débiles y mejoras

> Comprobado el 27 de diciembre de 2026 en el clúster, con la versión v1.2.1.
> Las secciones 1 a 4 describen lo que hay. Las secciones 5 a 7 son una valoración y propuestas: **nada de lo propuesto está hecho ni probado**.

## 1. Resumen

El agente **genera** información (progreso, logs, métricas y coste), pero **no la recoge ni la conserva** de forma central. En el clúster no hay Prometheus, Grafana, Loki ni recolector de trazas.

```text
 Backend ──► progreso ───────► interfaz          (se pierde al reiniciar)
         ──► logs stdout ────► kubectl logs      (se pierden al reemplazar el pod)
         ──► /metrics/ ──────► (nadie las lee)
         ──► /api/usage ─────► interfaz          (se pierde al reiniciar)
         ──► Bedrock ────────► CloudWatch y CloudTrail   (se conservan en AWS)
```

| Señal | Dónde verla | ¿Sobrevive a un reinicio? |
|---|---|---|
| Progreso de una sesión | Interfaz | No |
| Logs | `kubectl logs` | No, si se reemplaza el pod |
| Métricas | `/metrics/` | No |
| Coste estimado | Interfaz, `/api/usage` | No |
| Salud | `/healthz`, `/readyz` | No aplica |
| Uso de Bedrock | CloudWatch, CloudTrail | Sí |

## 2. Qué existe

### 2.1 Progreso en la interfaz

Cada sesión muestra sus pasos (lecturas, validación, acciones) con el segundo en que ocurrieron. Se guarda en memoria (`sessions.py`), para las últimas 200 sesiones como máximo.

El estado de cada sesión (informe, plan, resultados y verificación) sí se conserva en Postgres.

### 2.2 Logs

Salen por la salida estándar (`infra/logging_config.py`). El nivel se ajusta con `LOG_LEVEL`.

| Se registra | Ejemplo de mensaje | Origen |
|---|---|---|
| Lecturas del clúster | `tool list_namespaces()` | `agent/loop.py` |
| Decisión sobre un plan | `plan <id> approved` | `sessions.py` |
| Acciones ejecutadas y resultado | `action create_lab_namespace args={...} result=...` | `tools/write.py` |
| Planes rechazados por la validación | `submit_plan rejected: ...` | `agent/loop.py` |
| Errores | Excepción completa | Varios |

Los mensajes de la aplicación son JSON:

```json
{"time": "2026-12-27 11:10:27,850", "level": "INFO", "logger": "app.agent.loop", "msg": "tool list_namespaces()"}
```

Los accesos HTTP (Uvicorn) salen en **texto plano**. Las sondas de salud y la consulta del estado de sesión se omiten para reducir ruido.

```bash
kubectl -n ai-agent logs deploy/ai-agent-backend -f                    # en directo
kubectl -n ai-agent logs deploy/ai-agent-backend | grep '"plan '       # decisiones
kubectl -n ai-agent logs deploy/ai-agent-backend | grep '"action '     # cambios ejecutados
```

#### Trazas de las llamadas a Bedrock (v1.4.0, activadas)

Por defecto (`LOG_BEDROCK_CALLS: "true"` en `configmap.yaml`), cada llamada al modelo escribe una línea JSON con el campo `trace`:

| Campo | Contenido |
|---|---|
| `session_id`, `role`, `turn` | A qué sesión, fase y turno pertenece |
| `system`, `tools` | Prompt del sistema y herramientas; solo en el primer turno de cada conversación |
| `input`, `output` | El mensaje nuevo enviado y la respuesta |
| `stop_reason`, `usage`, `seconds`, `request_id` | Resultado, tokens, duración e identificador de AWS |

Para desactivarlo: cambia el valor a `"false"`, ejecuta `deploy.sh` y reinicia el backend. Para leerlo:

```bash
# Todas, con formato
kubectl -n ai-agent logs deploy/ai-agent-backend | grep '"trace"' | python3 -m json.tool --json-lines
# Solo una sesión
kubectl -n ai-agent logs deploy/ai-agent-backend | grep '"trace"' | grep '<session_id>' | python3 -m json.tool --json-lines
```

> 🚨 Los logs contendrán peticiones, logs y manifiestos del clúster. La censura de credenciales **no es completa** y cada texto se recorta a 16.000 caracteres. Quien pueda leer los logs del pod ve ese contenido, incluido el propio agente, que puede leer sus logs. Desactívalo si el clúster tiene datos sensibles o lo comparten varias personas.

### 2.3 Métricas

Definidas en `infra/metrics.py`, en formato Prometheus.

| Métrica | Tipo | Etiquetas |
|---|---|---|
| `agent_tool_calls_total` | Contador | `tool`, `outcome` (`success`, `error`) |
| `agent_graph_node_seconds` | Histograma | `node` |
| `agent_llm_tokens_total` | Contador | `role` (fase), `direction` (`input`, `output`, `cache_read`, `cache_write`) |
| `agent_remediation_outcomes_total` | Contador | `outcome` (`succeeded`, `failed_attempt`, `exhausted`) |

Además salen las métricas estándar del proceso Python.

```bash
# En una terminal
kubectl -n ai-agent port-forward deploy/ai-agent-backend 8000:8000
# En otra
curl -s http://localhost:8000/metrics/ | grep '^agent_'
curl -s http://localhost:8000/api/usage
```

### 2.4 Coste

`infra/usage_tracker.py` suma tokens por fase (`diagnosis`, `planning`, `verification`) y calcula el coste con los precios de `configmap.yaml`. Es una **estimación** desde el último arranque.

### 2.5 Salud

| Ruta | Comprueba | No comprueba |
|---|---|---|
| `/healthz` | Que el proceso responde | Nada más |
| `/readyz` | API de Kubernetes y credenciales de AWS | **Postgres ni Bedrock** |

### 2.6 En AWS

CloudWatch da llamadas y tokens, y CloudTrail quién llamó. Los comandos y ejemplos están en [acceso-bedrock.md](acceso-bedrock.md), sección 9.

## 3. Seguir una petición hoy

| Pregunta | Cómo responderla |
|---|---|
| ¿Qué leyó el agente? | Pasos en la interfaz, o líneas `tool` del log |
| ¿Qué plan propuso y qué pasó? | La sesión en la interfaz, o su historial (ver [langgraph.md](langgraph.md), sección 11) |
| ¿Qué cambió en el clúster? | Líneas `action` del log |
| ¿Quién lo aprobó? | **No se puede saber** |
| ¿Cuánto costó esa petición? | **No se puede saber**: el coste es un total por fase |
| ¿Por qué tardó tanto? | Solo en parte, con el segundo de cada paso en la interfaz |

## 4. Lo que está bien

- Logs de la aplicación en JSON y métricas en un formato estándar.
- Cada acción ejecutada queda registrada con sus argumentos y su resultado.
- Los tokens se separan por fase, incluida la caché.
- No se envían datos a servicios de trazas externos: LangSmith está desactivado.

## 5. Puntos débiles

Gravedad: 🔴 urgente antes de un uso real · 🟠 importante · 🟡 mejora.

| # | Gravedad | Debilidad | Consecuencia |
|---|---|---|---|
| O1 | 🔴 | **No hay auditoría:** no se sabe quién aprobó, y el registro está solo en los logs del pod | No se puede reconstruir un incidente |
| O2 | 🟠 | **Nadie recoge las métricas.** La política de red solo deja entrar al frontend | Sin histórico, paneles ni alertas |
| O3 | 🟠 | **Los logs se pierden** al reemplazar el pod, por ejemplo en cada despliegue | Sin historial para investigar |
| O4 | 🟠 | **Las líneas `tool` y `action` no llevan el identificador de sesión** | Con varias sesiones a la vez, se mezclan |
| O5 | 🟠 | **El histograma de duración llega solo hasta 10 s.** En la comprobación, 6 de 9 diagnósticos los superaban | No se pueden calcular percentiles útiles |
| O6 | 🟠 | **No hay métricas de Bedrock en el agente:** latencia, errores ni reintentos | No se distingue un modelo lento de un agente lento |
| O7 | 🟠 | **`/readyz` no comprueba Postgres ni Bedrock** | Figura como sano sin poder trabajar |
| O8 | 🟠 | **Los logs no pasan por la censura de credenciales**, y las acciones registran hasta 500 caracteres de argumentos | Un dato sensible en un manifiesto quedaría en el log |
| O9 | 🟡 | No hay trazas | No se ve el desglose de tiempo de una petición |
| O10 | 🟡 | Los accesos HTTP no son JSON | Complica procesar los logs |
| O11 | 🟡 | El coste no es una métrica y se reinicia | No se puede alertar por gasto |
| O12 | 🟡 | No se mide la calidad: aprobaciones, rechazos, correcciones del plan | No se sabe si el agente mejora |

## 6. Cómo mejorar

### Fase 1: cambios pequeños en el código

| Mejora | Resuelve | Esfuerzo |
|---|---|---|
| Añadir `session_id` a todas las líneas de log (con `contextvars`, cuidando los hilos) | O4 | Bajo |
| Definir intervalos del histograma hasta varios minutos, por ejemplo `1, 5, 10, 20, 30, 60, 120, 300` | O5 | Bajo |
| Pasar los mensajes de log por `sanitize()` | O8 | Bajo |
| Accesos HTTP también en JSON | O10 | Bajo |
| Comprobar Postgres en `/readyz` | O7 (en parte) | Bajo |
| Métricas de duración y errores de cada llamada a Bedrock, y de coste | O6, O11 | Bajo |
| Contadores de planes aprobados, rechazados y corregidos | O12 | Bajo |

### Fase 2: recoger y conservar

| Mejora | Resuelve | Esfuerzo |
|---|---|---|
| Prometheus y Grafana, con una NetworkPolicy que les permita entrar al puerto 8000 | O2 | Medio |
| Logs a un almacén central (Loki o CloudWatch Logs) | O3 | Medio |
| Login y tabla de auditoría en Postgres: quién, qué plan, cuándo y resultado | O1 | Medio |

El puerto 8000 sirve también la API, que permite aprobar planes. Antes de abrirlo a Prometheus conviene **publicar las métricas en otro puerto**.

### Fase 3: trazas y calidad

| Mejora | Resuelve | Esfuerzo |
|---|---|---|
| Trazas con OpenTelemetry: petición → nodo → llamada al modelo → herramienta, en un sistema propio | O9, O6 | Medio |
| Batería de evaluación con fallos conocidos, medida en cada cambio | O12 | Alto |

> 🔐 Las trazas y los logs centralizados pueden contener datos del clúster. Define antes quién accede y cuánto tiempo se conservan. No envíes el contenido de los mensajes a servicios externos.

## 7. Paneles y alertas propuestos

Necesitan Prometheus (fase 2). Las consultas son orientativas y **no se han ejecutado**.

| Panel | Consulta |
|---|---|
| Tokens por fase y hora | `sum by (role, direction) (increase(agent_llm_tokens_total[1h]))` |
| Lecturas con error | `sum by (tool) (rate(agent_tool_calls_total{outcome="error"}[15m]))` |
| Duración p95 por paso | `histogram_quantile(0.95, sum by (le, node) (rate(agent_graph_node_seconds_bucket[15m])))` |
| Éxito de los arreglos | `sum by (outcome) (increase(agent_remediation_outcomes_total[24h]))` |

| Alerta | Condición orientativa |
|---|---|
| Agente caído | El backend deja de responder a la recogida durante 5 minutos |
| Gasto alto | Tokens de la última hora por encima de un límite acordado |
| Muchos errores de lectura | Más del 20 % de lecturas con error durante 15 minutos |
| Arreglos sin éxito | Algún resultado `exhausted` |

La duración p95 solo será útil después de corregir O5.

## 8. Por dónde empezar

1. Identificador de sesión en los logs, intervalos del histograma y censura de los logs (O4, O5, O8).
2. Prometheus y Grafana, con las métricas en un puerto aparte (O2).
3. Logs centralizados (O3).
4. Login y auditoría (O1). Es lo más grave, pero requiere antes identificar a los usuarios.

Ver también: [arquitectura.md](arquitectura.md) y [postgres.md](postgres.md).
