# 🐘 PostgreSQL: para qué sirve, cómo se usa, debilidades y líneas futuras

> Comprobado el 27 de diciembre de 2026 en el clúster, con el agente v1.2.1 y PostgreSQL 16.16.
> Las secciones 1 a 6 describen lo que hay. Las secciones 7 a 9 son una valoración y propuestas: **nada de lo propuesto está hecho**.

## 1. Para qué sirve

Es la **memoria del agente**. Guarda dos memorias y, desde la v1.3.0, un registro de respuestas (ver 4.2):

| Memoria | Para qué | Quién la escribe | Alcance |
|---|---|---|---|
| **Checkpoints** de LangGraph | Pausar una sesión para esperar tu aprobación y continuarla después, incluso tras un reinicio | LangGraph (`PostgresSaver`) | Una sesión |
| **Historial** de peticiones | Que el agente entienda referencias como «el pod de antes» | `conversation_store.py` | Entre sesiones |

**No guarda** la conversación interna con el modelo, el progreso en pantalla, el coste ni las métricas. Eso vive en la memoria del backend y se pierde al reiniciar.

## 2. Despliegue

Definido en `k8s/manifests/postgres.yaml`:

| Elemento | Valor |
|---|---|
| Objeto | StatefulSet `ai-agent-postgres`, 1 réplica, en `ai-agent` |
| Imagen | `public.ecr.aws/docker/library/postgres:16-bookworm` |
| Acceso | Service sin IP propia, puerto 5432 |
| Disco | PVC `data-ai-agent-postgres-0`, 5 GiB, `local-path` (disco del nodo) |
| Usuario y base de datos | `ai_agent` / `ai_agent` |
| Contraseña | Secret `ai-agent-db`, aleatoria, creada por `deploy.sh` |
| Recursos | Pide 100m de CPU y 256 MiB; límite de 512 MiB |
| Seguridad | Sin root, sin capacidades, sin token de Kubernetes |
| Red | Solo admite conexiones del backend |

## 3. Cómo se conecta el backend

El backend recibe `DATABASE_URL` y abre **dos grupos de conexiones**:

| Grupo | Fichero | Conexiones |
|---|---|---|
| Checkpoints | `infra/checkpointer.py` | De 1 a 10 |
| Historial | `infra/conversation_store.py` | De 1 a 2 |

El máximo, 12, queda lejos del límite del servidor (100).

Al arrancar, `entrypoint.sh` espera a que Postgres responda (30 intentos) y el backend crea las tablas si no existen.

Sin `DATABASE_URL`, todo se guarda en memoria. Se usa así en los tests.

## 4. Tablas

| Tabla | Contenido | Dueño |
|---|---|---|
| `checkpoints` | Una foto del estado por cada paso del grafo (JSONB) | LangGraph |
| `checkpoint_blobs` | Valores de los campos del estado, en formato msgpack | LangGraph |
| `checkpoint_writes` | Escrituras de cada tarea, previas a consolidar el paso | LangGraph |
| `checkpoint_migrations` | Versión del esquema (ahora, 9) | LangGraph |
| `conversation_turns` | `session_id`, `request`, `answer`, `updated_at` | El proyecto |

- Las tablas de LangGraph se relacionan por `thread_id`, que es el identificador de sesión.
- `checkpoint_blobs` es binario: no se lee bien con SQL. Para ver el estado de una sesión, usa `get_state_history` (ver [langgraph.md](langgraph.md), sección 11).
- No hay claves foráneas entre tablas.

### 4.1 Cuándo se escribe

```text
 Petición ──► se lee el historial (10 últimas)
    │
    ▼
 Cada paso del grafo ──► checkpoint
    │
    ▼
 Decisión del usuario ──► checkpoint (update_state)
    │
    ▼
 Sesión terminada o esperando decisión ──► historial (una fila por sesión)
```

El historial guarda como máximo 1.500 caracteres de la petición y 1.500 de la respuesta. La respuesta incluye diagnóstico, plan, acciones aplicadas y verificación. No se escribe si la sesión acaba en error o espera a que elijas problemas o reintentes.

### 4.2 Respuestas y grado de respaldo (`agent_responses`, v1.3.0)

Una fila por cada diagnóstico y cada verificación, con la respuesta completa.

| Columna | Contenido |
|---|---|
| `session_id`, `created_at` | Sesión y momento |
| `kind` | `diagnosis` o `verification` |
| `request`, `response` | Petición y respuesta, con las credenciales censuradas |
| `reads` | Número de evidencias usadas |
| `goal_achieved` | Solo en verificaciones: si el arreglo funcionó |
| `score` | 0 a 100: porcentaje de afirmaciones respaldadas por la evidencia |
| `claims` | Cada afirmación con `supported`, `unsupported` o `contradicted` |
| `note` | Por qué no hay puntuación, o avisos |

> ⚠️ **`score` no es un grado de verdad.** Indica cuánto de la respuesta se apoya en lo que el agente leyó. Lo decide otro modelo, que puede equivocarse, y no detecta lo que el agente no llegó a leer.

La puntuación se calcula en segundo plano, con **una llamada más al modelo por respuesta**, así que aumenta el coste. Se desactiva con `GRADE_RESPONSES: "false"` en `configmap.yaml`. `score` queda vacío si no hubo lecturas, si falla la evaluación o si la respuesta es anterior a este registro.

```sql
-- Últimas respuestas
SELECT created_at, kind, score, goal_achieved, left(request, 50), left(response, 80)
FROM agent_responses ORDER BY created_at DESC LIMIT 10;

-- Respuestas poco respaldadas, con las afirmaciones dudosas
SELECT r.id, r.score, c->>'verdict' AS veredicto, c->>'claim' AS afirmacion
FROM agent_responses r, jsonb_array_elements(r.claims) c
WHERE r.score < 80 AND c->>'verdict' <> 'supported' ORDER BY r.score;

-- Media por tipo
SELECT kind, count(score) AS evaluadas, round(avg(score)) AS media FROM agent_responses GROUP BY kind;
```

Para copiar las respuestas anteriores (sin puntuación):

```bash
kubectl -n ai-agent exec deploy/ai-agent-backend -- python -m app.backfill_responses
```

El borrado de 6.4 no incluye esta tabla: añade `DELETE FROM agent_responses WHERE session_id IN (SELECT thread_id FROM old);`.

## 5. Tamaño actual

| Dato | Valor |
|---|---|
| Base de datos completa | 9,5 MB (incluye el catálogo de Postgres) |
| Sesiones / checkpoints | 27 / 140 |
| Filas de historial | 26 |
| Tabla más grande | `checkpoints`, 528 KB |

Lo que más ocupa dentro de los blobs es la entrada de cada sesión (317 KB) y la copia del historial (174 KB): **cada sesión vuelve a guardar el texto de las anteriores**.

## 6. Operación

### 6.1 Consultar

```bash
kubectl -n ai-agent exec -it ai-agent-postgres-0 -- psql -U ai_agent ai_agent
```

```sql
-- Últimas peticiones
SELECT updated_at, left(request, 60) FROM conversation_turns ORDER BY updated_at DESC LIMIT 10;

-- Sesiones con más checkpoints
SELECT thread_id, count(*) FROM checkpoints GROUP BY 1 ORDER BY 2 DESC LIMIT 5;

-- Espacio por tabla
SELECT relname, pg_size_pretty(pg_total_relation_size(relid)) FROM pg_stat_user_tables;
```

> 🔐 El contenido incluye peticiones, nombres de recursos, diagnósticos y planes. Trátalo como datos sensibles.

### 6.2 Copia de seguridad

No hay copias automáticas. Manual:

```bash
mkdir -p ~/ai-agent-backups && chmod 700 ~/ai-agent-backups
(umask 077; kubectl -n ai-agent exec ai-agent-postgres-0 -- pg_dump -U ai_agent ai_agent \
  | gzip > ~/ai-agent-backups/copia-$(date +%F-%H%M).sql.gz)
```

Probado el 27 de diciembre: la copia se cargó sin errores en un Postgres vacío y conservó las 27 sesiones y los 140 checkpoints.

### 6.3 Restaurar

> 🚨 **Borra la base de datos actual.** Haz antes una copia. Este procedimiento **no se ha ejecutado en el clúster**.

```bash
kubectl -n ai-agent scale deploy/ai-agent-backend --replicas=0
kubectl -n ai-agent exec ai-agent-postgres-0 -- psql -U ai_agent -d postgres \
  -c 'DROP DATABASE ai_agent WITH (FORCE)' -c 'CREATE DATABASE ai_agent'
gunzip -c ~/ai-agent-backups/<copia>.sql.gz \
  | kubectl -n ai-agent exec -i ai-agent-postgres-0 -- psql -v ON_ERROR_STOP=1 -U ai_agent ai_agent
kubectl -n ai-agent scale deploy/ai-agent-backend --replicas=1
```

### 6.4 Borrar sesiones antiguas

Nada se borra solo. Para eliminar las sesiones sin actividad en 30 días:

> 🚨 **No se puede deshacer** y **no se ha ejecutado**. Haz antes una copia. Las sesiones antiguas pendientes de aprobación también se borran.

```sql
BEGIN;
CREATE TEMP TABLE old ON COMMIT DROP AS
  SELECT thread_id FROM checkpoints GROUP BY thread_id
  HAVING max((checkpoint->>'ts')::timestamptz) < now() - interval '30 days';
DELETE FROM checkpoint_writes WHERE thread_id IN (SELECT thread_id FROM old);
DELETE FROM checkpoint_blobs  WHERE thread_id IN (SELECT thread_id FROM old);
DELETE FROM checkpoints       WHERE thread_id IN (SELECT thread_id FROM old);
DELETE FROM conversation_turns WHERE session_id IN (SELECT thread_id FROM old);
COMMIT;
```

### 6.5 Problemas frecuentes

| Síntoma | Causa probable | Qué hacer |
|---|---|---|
| Backend no arranca: `Postgres is unreachable` | Pod de Postgres caído o red | `kubectl -n ai-agent get pods` y sus logs |
| `password authentication failed` | Se recreó el Secret, pero el disco conserva la contraseña anterior | Cambiarla dentro de Postgres para que coincida con el Secret |
| Pod de Postgres en `Pending` | El nodo de su volumen no está disponible | Recuperar el nodo; el volumen no se mueve |
| La interfaz da errores, pero el backend figura `Ready` | `/readyz` no comprueba la base de datos | Revisar Postgres |

## 7. Debilidades

Gravedad: 🔴 urgente antes de un uso real · 🟠 importante · 🟡 mejora.

| # | Gravedad | Debilidad | Consecuencia |
|---|---|---|---|
| D1 | 🔴 | **Sin copias automáticas** | Un fallo borra historial y sesiones |
| D2 | 🔴 | **Disco local de un solo nodo**, con política `Delete` | Si se pierde el nodo o se borra el PVC, no hay recuperación |
| D3 | 🟠 | **La aplicación se conecta como superusuario** | Si se compromete el backend, control total de Postgres |
| D4 | 🟠 | **Sin retención.** Los datos crecen y se conservan siempre | Más disco y más datos sensibles expuestos |
| D5 | 🟠 | **El límite de 5 GiB no se aplica** con `local-path`: el pod ve los 96 GB del nodo | Puede llenar el disco del nodo y afectar a otros pods |
| D6 | 🟠 | **El historial es común** a todos los usuarios | Se mezcla información |
| D7 | 🟠 | **`/readyz` no comprueba la base de datos** | El fallo se descubre al usar la interfaz |
| D8 | 🟡 | Sin TLS entre backend y Postgres (`ssl = off`) | El tráfico entre pods va sin cifrar, salvo que lo cifre la red |
| D9 | 🟡 | La base de datos no cifra los datos en disco (el cifrado del volumen EC2 no se ha comprobado) | Riesgo si se accede al disco |
| D10 | 🟡 | Dentro del pod, las conexiones locales no piden contraseña (valor por defecto de la imagen) | Quien pueda hacer `exec` accede a todo |
| D11 | 🟡 | La contraseña no se rota | Si se filtra, sigue valiendo |
| D12 | 🟡 | Etiqueta de imagen `16-bookworm`, que cambia con el tiempo | Versión distinta sin haberlo decidido |
| D13 | 🟡 | El historial se repite en cada sesión | Crecimiento innecesario |
| D14 | 🟡 | Una sola réplica | Si se reinicia, el agente se detiene |

## 8. Mejoras

| Prioridad | Mejora | Resuelve | Esfuerzo |
|---|---|---|---|
| 1 | CronJob con `pg_dump` diario a un bucket S3 cifrado, y prueba periódica de restauración | D1, D2 | Medio |
| 2 | Usuario de aplicación sin privilegios de superusuario | D3 | Bajo |
| 3 | Comprobar Postgres en `/readyz` | D7 | Bajo |
| 4 | CronJob de retención (ver 6.4) | D4, D13 en parte | Bajo |
| 5 | `StorageClass` con `Retain` y volumen EBS, mediante su driver CSI | D2, D5, D9 | Medio |
| 6 | Fijar la imagen por *digest* | D12 | Bajo |
| 7 | TLS y rotación de la contraseña | D8, D11 | Medio |

Sobre la prioridad 1: el backup necesita permisos para escribir en S3, y la política de red debe permitir a ese pod llegar a Postgres.

## 9. Líneas futuras

| Línea | Qué aporta | Cuándo tiene sentido |
|---|---|---|
| **Base de datos gestionada** (Amazon RDS o Aurora PostgreSQL) | Copias, parches y alta disponibilidad gestionados | Si pasa de PoC a uso real |
| **Operador de Postgres** (por ejemplo, CloudNativePG) | Réplicas y copias dentro del clúster | Si se quiere seguir en Kubernetes |
| **Tabla de auditoría** | Quién aprobó qué plan y con qué resultado | Al añadir login |
| **Historial por usuario** | Separar la memoria de cada persona | Al añadir login |
| **Guardar coste y progreso** | No perderlos al reiniciar y permitir varias réplicas | Para límites de gasto |
| **Búsqueda semántica con `pgvector`** | Recuperar incidentes parecidos, no solo los 10 últimos | Con historial suficiente y una forma de medir si ayuda |
| **Base de conocimiento** | Guías y causas habituales del entorno | Después de la anterior |

## 10. Conclusión

Para una PoC cumple su función: sesiones que sobreviven a reinicios con muy poca configuración. **Antes de confiar en ella hacen falta, como mínimo, copias automáticas fuera del nodo y un usuario sin superprivilegios.**

Ver también: [arquitectura.md](arquitectura.md), [langgraph.md](langgraph.md) y [entorno.md](entorno.md).
