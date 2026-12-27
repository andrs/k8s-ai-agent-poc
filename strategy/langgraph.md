# 🕸️ LangGraph y LangChain: cómo los usa el agente

> Comprobado el 27 de diciembre de 2026 con el agente v1.2.1, `langgraph` 1.3.6, `langgraph-checkpoint-postgres` 3.3.0 y `langchain-core` 1.9.7.
> Las rutas son relativas a `agent-backend/app/`.

## 1. Resumen

| Librería | Para qué se usa | Dónde |
|---|---|---|
| **LangGraph** | Ordenar los pasos, **pararse a esperar a una persona** y guardar el estado | `agent/graph.py`, `agent/nodes.py`, `sessions.py`, `infra/checkpointer.py` |
| **LangChain** (solo `langchain-core`) | El decorador `@tool`, que describe las herramientas de lectura | `tools/read.py`, `tools/helm.py` |
| **Ninguna de las dos** | Llamar al modelo, el bucle de herramientas y ejecutar los cambios | `infra/bedrock.py`, `agent/loop.py`, `tools/write.py` |

La idea principal: **LangGraph decide cuándo se ejecuta cada paso, el modelo decide qué investigar y proponer, y el código decide qué se puede ejecutar.**

```text
 Interfaz ──► FastAPI (main.py) ──► Sessions (sessions.py)
                                        │  invoke / get_state / update_state
                                        ▼
                                   LangGraph (graph.py) ◄──► Postgres (checkpoints)
                                        │  un nodo cada vez
                                        ▼
                                   nodes.py ──► run_loop (loop.py) ──► Bedrock (boto3)
                                        │             │
                                        │             └──► herramientas @tool ──► lectura del clúster
                                        ▼
                                   write.py ──► cambios aprobados en el clúster
```

## 2. Conceptos básicos de LangGraph

| Concepto | Qué es | En este proyecto |
|---|---|---|
| **Estado** | Datos que comparten los pasos | `AgentState` |
| **Nodo** | Función que recibe el estado y devuelve cambios | `diagnose_node`, `propose_node`... |
| **Arista** | Qué nodo va después. Puede ser condicional | `add_edge`, `add_conditional_edges` |
| **Checkpointer** | Guarda el estado después de cada paso | `PostgresSaver` |
| **Thread** | Una ejecución con su propio historial | Una sesión: `thread_id` = `session_id` |
| **Interrupción** | Parada antes de un nodo | `interrupt_before` |
| **Contexto** | Objetos de ejecución que no se guardan | `Run` |

## 3. El grafo

```text
            inicio
              │
              ▼
          diagnose ──────────────► FIN   (pregunta, o nada que arreglar)
              │
              ├── más de un problema ──► ⏸ select_issues
              │                                 │
              ▼                                 │
      propose_remediation ◄─────────────────────┘
              │
              ▼
     ⏸ apply_remediation ◄──────────┐
              │                     │
              ▼                     │
      verify_remediation            │
              │                     │
              ├── objetivo cumplido, o intentos agotados ──► FIN
              │                     │
              └──► ⏸ propose_retry ─┘

 ⏸ = el grafo se para ANTES de ese nodo y espera a una persona
```

### 3.1 Los nodos

| Nodo | Qué hace | ¿Llama al modelo? | ¿Modifica el clúster? |
|---|---|---|---|
| `diagnose` | Investiga y escribe el informe | Sí | No |
| `select_issues` | Nada: existe para que el grafo se pare ahí | No | No |
| `propose_remediation` | Prepara un plan y lo valida con un dry-run | Sí | No |
| `propose_retry` | Igual que el anterior, tras un intento fallido | Sí | No |
| `apply_remediation` | Ejecuta exactamente el plan aprobado | **No** | **Sí** |
| `verify_remediation` | Vuelve a leer el clúster y decide si funcionó | Sí | No |

El único nodo que modifica el clúster no llama al modelo: ejecuta la lista de acciones ya aprobada.

`propose_remediation` y `propose_retry` usan **la misma función**, `propose_node`. Son dos nodos porque la parada se define por nodo: el primer plan se prepara sin preguntar, pero cada reintento espera a que el usuario lo pida.

### 3.2 Construcción

Extracto de `agent/graph.py`:

```python
workflow = StateGraph(AgentState, context_schema=Run)
workflow.add_node("diagnose", diagnose_node)
...
workflow.set_entry_point("diagnose")
workflow.add_conditional_edges("diagnose", route_after_diagnose,
                               ["select_issues", "propose_remediation", END])
...
compiled_graph = workflow.compile(
    checkpointer=build_checkpointer(),
    interrupt_before=["select_issues", "apply_remediation", "propose_retry"],
)
```

`compile()` se ejecuta al importar el módulo. Por eso el backend necesita Postgres para arrancar, y `entrypoint.sh` espera a que responda.

### 3.3 Las decisiones de ruta

Son funciones normales de Python en `agent/nodes.py`. El modelo rellena los datos, pero **la ruta la decide el código**:

| Función | Condición | Siguiente |
|---|---|---|
| `route_after_diagnose` | `remediation_needed` es falso | Fin |
| | Hay más de un problema | `select_issues` |
| | En otro caso | `propose_remediation` |
| `route_after_verify` | Objetivo cumplido | Fin |
| | Ya hay `MAX_REMEDIATION_ATTEMPTS` intentos | Fin |
| | En otro caso | `propose_retry` |

## 4. El estado

`AgentState` (`agent/state.py`) es un `TypedDict` con `total=False`: ningún campo es obligatorio.

| Campo | Quién lo escribe | Contenido |
|---|---|---|
| `user_request`, `history` | `Sessions.query` | Petición y resumen de peticiones anteriores |
| `diagnostic_report`, `remediation_needed`, `issues` | `diagnose` | Resultado del diagnóstico |
| `selected_issues` | El usuario | Problemas que quiere arreglar |
| `guidance` | El usuario | Instrucciones para cambiar el plan |
| `plan` | `propose_*` | Identificador, resumen y acciones con avisos |
| `approval` | Varios (ver 5.3) | Situación de la aprobación |
| `results` | `apply_remediation` | Resultado de cada acción |
| `attempts`, `goal_achieved` | `verify_remediation` | Historial de intentos y veredicto |
| `stopped` | El usuario | No quiere más reintentos |

### 4.1 Cómo se actualiza

Cada nodo devuelve **solo los campos que cambia**, y LangGraph los combina con el resto:

```python
return {"results": results, "approval": "used"}
```

> ⚠️ **No hay reducers**, así que un campo devuelto **sustituye** al anterior, también en las listas. Para añadir un elemento hay que devolver la lista completa, como hace `verify_node`:
> ```python
> attempts = [*(state.get("attempts") or []), nuevo_intento]
> ```

### 4.2 Lo que no está en el estado

- **La conversación con el modelo.** Los mensajes, el razonamiento y las respuestas de las herramientas viven dentro de `run_loop` y se descartan al terminar el nodo. Entre nodos solo pasan los resultados: informe, plan y veredicto.
- **El progreso que ve el usuario** (`steps`) y la señal de cancelar. Están en memoria, en `Activity`.

### 4.3 El contexto `Run`

`Run` lleva dos funciones: informar del progreso y comprobar si se ha cancelado. No se pueden guardar en una base de datos, así que se pasan como contexto y no como estado:

```python
self._graph.invoke(graph_input, config, context=Run(step, activity.cancel.is_set))
```

LangGraph lo entrega a cada nodo en `runtime.context`. El decorador `_node` de `nodes.py` lo extrae y además mide la duración del paso para las métricas.

## 5. La aprobación humana

### 5.1 Parar y continuar

```text
 1. invoke({"user_request": ...})   ejecuta diagnose y propose_remediation
 2. interrupt_before                el grafo se para y invoke() termina
 3. get_state(...).next             → ("apply_remediation",)
 4. El usuario pulsa Apply
 5. update_state({"approval": "approved"}, as_node="propose_remediation")
 6. invoke(None)                    continúa desde el checkpoint
```

- Mientras espera **no hay ningún hilo bloqueado**: el estado está en Postgres y puede esperar días.
- `invoke(None)` significa «continúa». Con un diccionario, empieza una ejecución nueva.
- `as_node` indica a LangGraph en nombre de qué nodo se escribe, y eso determina **qué nodo va después**.

### 5.2 Acciones del usuario

| Acción | Endpoint | Escribe como | Sigue en |
|---|---|---|---|
| Elegir problemas | `/api/select-issues` | `select_issues` | `propose_remediation` |
| Aprobar | `/api/decision` | `propose_remediation` | `apply_remediation` |
| Rechazar | `/api/decision` | `propose_remediation` | No continúa |
| Reintentar | `/api/retry` | (no escribe) | `propose_retry` |
| Dejar de reintentar | `/api/retry` | `verify_remediation` | No continúa |
| Dar instrucciones sobre un plan | `/api/guidance` | `select_issues` | `propose_remediation` |
| Dar instrucciones tras un fallo | `/api/guidance` | `verify_remediation` | `propose_retry` |

Al dar instrucciones, escribir como `select_issues` hace que el grafo **vuelva a planificar** en lugar de aplicar el plan anterior.

### 5.3 Protección contra aprobaciones repetidas

`interrupt_before` solo detiene el grafo. Que lo aprobado sea exactamente lo que se ejecuta depende de `approval` y del identificador del plan:

| Valor de `approval` | Significado |
|---|---|
| `pending` | Plan nuevo, esperando decisión |
| `approved` | Aprobado; se va a ejecutar |
| `used` | Ya se ejecutó. No vale para otro intento |
| `rejected` | Rechazado |
| `superseded` | El usuario pidió cambios; ese plan ya no vale |

1. `decide()` exige que el `plan_id` recibido sea el del plan actual. Si ha cambiado, responde 409.
2. La aprobación se guarda **antes** de ejecutar, con un bloqueo que impide usarla dos veces.
3. `apply_node` vuelve a comprobar que sea `approved`; si no, lanza un error.
4. `execute_plan` repite el dry-run del plan antes de hacer cambios.

## 6. Persistencia

### 6.1 El checkpointer

`infra/checkpointer.py` elige según el entorno:

| `DATABASE_URL` | Checkpointer | Uso |
|---|---|---|
| Definida | `PostgresSaver`, con hasta 10 conexiones | Clúster |
| Vacía | `InMemorySaver` | Tests. Se pierde todo al reiniciar |

`saver.setup()` crea o migra las tablas en cada arranque: `checkpoints`, `checkpoint_blobs`, `checkpoint_writes` y `checkpoint_migrations`.

La tabla `conversation_turns` **no es de LangGraph**. La crea `infra/conversation_store.py` para recordar las últimas peticiones **entre sesiones**; los checkpoints solo sirven dentro de una.

### 6.2 Historial de una sesión real

El usuario pidió cambios en el primer plan y aprobó el segundo:

| Paso | Origen | Siguiente nodo | `approval` | Qué ha pasado |
|---|---|---|---|---|
| -1 | `input` | `__start__` | | Llega la petición |
| 0 | `loop` | `diagnose` | | Empieza |
| 1 | `loop` | `propose_remediation` | | Diagnóstico terminado, un solo problema |
| 2 | `loop` | `apply_remediation` ⏸ | `pending` | Primer plan, esperando decisión |
| 3 | `update` | `propose_remediation` | `superseded` | El usuario da instrucciones |
| 4 | `loop` | `apply_remediation` ⏸ | `pending` | Segundo plan, esperando decisión |
| 5 | `update` | `apply_remediation` | `approved` | El usuario aprueba |
| 6 | `loop` | `verify_remediation` | `used` | Cambios aplicados |
| 7 | `loop` | (ninguno) | `used` | Verificado: fin |

`loop` es un paso del grafo y `update` una escritura con `update_state`, es decir, una decisión del usuario.

### 6.3 Qué pasa si se reinicia el backend

| Situación | Resultado |
|---|---|
| Esperando una decisión | **Se conserva**: se puede aprobar después |
| Durante el diagnóstico o la planificación | La sesión queda en error; hay que repetir la petición |
| Mientras aplicaba cambios | Queda en error y **no se reanuda sola**, para no repetir cambios. Hay que revisar el clúster |

El checkpoint se guarda **entre** nodos, no dentro. Si un nodo se interrumpe, su trabajo parcial se pierde.

> ⚠️ **Una sola réplica del backend.** Los checkpoints se podrían compartir, pero el progreso, la cancelación y el bloqueo de `Sessions` están en memoria.

> ⚠️ **Nada borra los checkpoints antiguos.** La base de datos crece con cada sesión. Además contienen informes y planes, así que trátala como datos sensibles.

## 7. De la ejecución a la interfaz

`Sessions` es la única clase que usa el grafo compilado. Ejecuta `invoke` en segundo plano (4 hilos como máximo) y la interfaz consulta `/api/sessions/{id}`. El estado visible sale de `get_state()`:

| Situación del grafo | Lo que ve la interfaz |
|---|---|
| Hay un hilo trabajando | `running` |
| La última ejecución falló o se canceló en marcha | `error` |
| Plan rechazado, o sin más reintentos | `cancelled` |
| No hay siguiente nodo | `done` |
| Siguiente: `select_issues` | `awaiting_issue_selection` |
| Siguiente: `apply_remediation`, con acciones | `awaiting_decision` |
| Siguiente: `apply_remediation`, sin acciones | `no_action` |
| Siguiente: `propose_retry` | `awaiting_retry` |
| Cualquier otro caso | `error`: el backend se reinició |

El orden importa: se aplica la primera fila que se cumpla.

## 8. LangChain

### 8.1 Lo que se usa: `@tool`

El decorador convierte una función en una herramienta con nombre, descripción y esquema de argumentos:

```python
from langchain_core.tools import tool

@tool
def get_pod_logs(pod_name: str, namespace: str, container: Optional[str] = None,
                 tail_lines: int = 50, previous: bool = False) -> str:
    """Retrieve logs for a specific pod or container. ..."""
```

| Atributo | Sale de | Para qué |
|---|---|---|
| `t.name` | Nombre de la función | Identificar la herramienta |
| `t.description` | Docstring | **El modelo la lee para decidir cuándo usarla** |
| `t.args_schema` | Tipos y valores por defecto | Describir los argumentos y validarlos |
| `t.invoke(args)` | | Validar y ejecutar |

Las 24 herramientas de lectura se registran en `READ_TOOLS` (`tools/__init__.py`). `loop.py` las traduce al formato de Bedrock:

```python
READ_SPECS = [_spec(t.name, " ".join(t.description.split()), t.args_schema.model_json_schema())
              for t in READ_TOOLS.values()]
```

### 8.2 Las acciones de escritura no son herramientas de LangChain

`set_image`, `apply_manifest`, `helm_install` y las demás son modelos de Pydantic en `tools/write.py`. El modelo **no puede llamarlas**: solo conoce su descripción y las incluye en un plan. Si fueran `@tool` y estuvieran en `READ_TOOLS`, se ejecutarían sin aprobación.

### 8.3 Lo que no se usa

| Pieza habitual | Qué hay en su lugar |
|---|---|
| `ChatBedrock` y otros modelos de LangChain | `converse()`, con `boto3` |
| Agentes predefinidos y `ToolNode` | `run_loop()` |
| Mensajes de LangChain (`HumanMessage`...) | Diccionarios con el formato de Bedrock |
| Plantillas de prompts | Cadenas de Python en `nodes.py` |
| Reducers como `add_messages` | Nada: los mensajes no están en el estado |
| LangSmith | Métricas de Prometheus y logs propios |

Con la llamada directa, el código controla la caché de prompts, el razonamiento y el historial, que solo puede crecer: los bloques de razonamiento de Claude dejan de ser válidos si cambia algo anterior.

> 🔐 **LangSmith está instalado** como dependencia de `langchain-core`, pero desactivado (comprobado en el pod). **No definas `LANGSMITH_TRACING` ni `LANGCHAIN_TRACING_V2`** en el backend: podría enviar datos del clúster a un servicio externo, y la política de red permite la salida por el puerto 443.

`langchain-core` no se puede quitar aunque se deje de usar `@tool`, porque LangGraph depende de él.

## 9. El bucle con el modelo: `run_loop`

Los nodos `diagnose`, `propose_*` y `verify_remediation` usan el mismo bucle, que ocurre **dentro** de un nodo. LangGraph no lo ve.

```text
 1. Envía al modelo: instrucciones, petición y herramientas
 2. El modelo pide lecturas    → se ejecutan (hasta 4 a la vez) → vuelve a 1
 3. El modelo entrega el resultado con submit_diagnosis, submit_plan o submit_verdict
 4. Se valida con Pydantic; en el plan, además, con un dry-run
      ├── correcto   → el nodo termina
      └── con errores → se devuelven al modelo para que corrija → vuelve a 1
```

- **Límite:** 20 turnos (`MAX_TURNS`). Cuatro turnos antes del final se le pide que concluya.
- **Resultado estructurado:** se obtiene con una herramienta `submit_*`, cuyo esquema sale de `Diagnosis`, `Plan` o `Verdict`.
- **Seguridad:** lo leído pasa por `sanitize()` y va dentro de `<cluster_data>`, para que el modelo lo trate como datos y no como órdenes.
- **Cancelación:** se comprueba en cada turno y entre las acciones de un plan.

## 10. Cómo ampliarlo

### Añadir una herramienta de lectura

1. Crea la función con `@tool` en `tools/read.py`, con tipos y un docstring claro.
2. Devuelve siempre texto. Si falla, empieza por `Error`: así `loop.py` lo marca como fallo.
3. Añádela a `READ_TOOLS`, en `tools/__init__.py`.
4. Comprueba que el rol `ai-agent-read` permite esa lectura.

> 🚨 Nunca pongas en `READ_TOOLS` algo que modifique el clúster: se saltaría la aprobación.

### Añadir una acción de escritura

1. Define sus argumentos (`Args` o `Namespaced`) y su función en `tools/write.py`. Debe respetar `ctx.dry_run`.
2. Añádela a `WRITE_TOOLS`. Su descripción llega al modelo automáticamente.
3. Ajusta el RBAC y, si hace falta, la política de admisión.

### Añadir un nodo

1. Escribe la función en `nodes.py` con `@_node("nombre")`. Recibe `state` y `run`, y devuelve solo lo que cambia.
2. Añade sus campos a `AgentState`.
3. Conéctalo en `graph.py` con `add_node` y sus aristas.
4. Si debe esperar a una persona, añádelo a `interrupt_before` **y** a `Sessions._status`. Sin lo segundo, la interfaz mostrará un error.

> ⚠️ Cambiar el nombre de un nodo o de un campo afecta a las sesiones guardadas que estén en espera.

## 11. Inspeccionar y probar

**Dibujar el grafo real** (formato Mermaid):

```bash
kubectl -n ai-agent exec -i deploy/ai-agent-backend -- python - <<'PY'
from app.agent import compiled_graph
print(compiled_graph.get_graph().draw_mermaid())
PY
```

**Ver el historial de una sesión:**

```bash
kubectl -n ai-agent exec -i deploy/ai-agent-backend -- python - <session_id> <<'PY'
import sys
from app.agent import compiled_graph
config = {"configurable": {"thread_id": sys.argv[1]}}
for s in reversed(list(compiled_graph.get_state_history(config))):
    print(s.metadata["step"], s.metadata["source"], s.next, s.values.get("approval"))
PY
```

**Contar sesiones y checkpoints:**

```bash
kubectl -n ai-agent exec ai-agent-postgres-0 -- psql -U ai_agent ai_agent \
  -c 'select count(distinct thread_id) sesiones, count(*) checkpoints from checkpoints'
```

**Tests.** `tests/test_agent.py` recorre el grafo completo con un modelo simulado y `InMemorySaver`, sin Bedrock ni clúster. Cubre la aprobación única, los reintentos, las instrucciones, la selección de problemas y el reinicio del backend:

```bash
sudo docker build --target test -t kubecheck-test agent-backend
sudo docker run --rm --network none kubecheck-test
```

## 12. Actualizar las versiones

1. Haz una copia de la base de datos (ver [entorno.md](entorno.md), sección 7.1): una versión nueva puede migrar las tablas al arrancar, y volver atrás podría no funcionar.
2. Cambia juntas las tres versiones de `requirements.txt`: `langgraph`, `langgraph-checkpoint-postgres` y `langchain-core`.
3. Resuelve antes las sesiones que estén esperando una decisión.
4. Sube `IMAGE_TAG` y ejecuta `build-push.sh`, que pasa los tests, y `deploy.sh`.
5. Comprueba el resultado con `smoke-test.sh`. Los tests usan `InMemorySaver`, así que **no prueban la parte de Postgres**.

## 13. Glosario rápido de la API

| Llamada | Qué hace | Dónde |
|---|---|---|
| `StateGraph(Estado, context_schema=...)` | Define el grafo | `graph.py` |
| `add_node`, `add_edge`, `add_conditional_edges` | Añade pasos y transiciones | `graph.py` |
| `compile(checkpointer, interrupt_before)` | Crea el grafo ejecutable | `graph.py` |
| `invoke(entrada, config, context=...)` | Ejecuta hasta una parada o el final | `sessions.py` |
| `invoke(None, config)` | Continúa desde el último checkpoint | `sessions.py` |
| `get_state(config)` | Lee los valores y el siguiente nodo | `sessions.py` |
| `update_state(config, valores, as_node=...)` | Escribe la decisión del usuario | `sessions.py` |
| `@tool` | Describe una herramienta de lectura | `read.py`, `helm.py` |
