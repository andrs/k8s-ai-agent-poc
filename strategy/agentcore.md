# 🧩 ¿Dónde está el núcleo del agente? Kubernetes frente a Amazon Bedrock AgentCore

> Escrito el 27 de diciembre de 2026, con la versión v1.2.1 del agente.

## La idea

**El núcleo y la ejecución del agente están en el clúster de Kubernetes. De Amazon Bedrock solo se usa el modelo.**

Este proyecto **no usa Amazon Bedrock AgentCore**, el servicio gestionado de AWS para ejecutar agentes. Conviene decir «núcleo del agente» y no «AgentCore», para no dar a entender que sí.

## Equivalencias

Lo que AgentCore ofrece como servicio, aquí se resuelve con componentes propios. La equivalencia es **aproximada**: sirve para orientarse, no significa que ofrezcan lo mismo.

| Componente de AgentCore | En este proyecto | Dónde está |
|---|---|---|
| **Runtime** (ejecutar el agente) | Pod `ai-agent-backend`, con FastAPI y LangGraph | Clúster |
| **Memory** (memoria) | Postgres: checkpoints e historial de peticiones | Clúster |
| **Gateway** (herramientas) | Funciones Python en `agent-backend/app/tools/`, sin MCP | Clúster |
| **Identity** (identidad) | ServiceAccount `ai-agent` para Kubernetes y rol IAM del nodo para AWS | Clúster y AWS |
| **Policy** (límites) | RBAC, políticas de admisión y aprobación humana | Clúster |
| **Observability** | Logs y métricas propias; hoy nadie recoge las métricas | Clúster |

## Qué ocurre dentro y fuera

```text
┌─ Clúster de Kubernetes ─────────────────┐        ┌─ AWS ──────────────┐
│  Agente: pasos, herramientas,           │ texto  │                    │
│  aprobación, memoria y ejecución        │ ─────► │  Amazon Bedrock    │
│                                         │ ◄───── │  (modelo Claude)   │
└─────────────────────────────────────────┘        └────────────────────┘
```

El modelo recibe texto y devuelve una respuesta o pide usar una herramienta. **La herramienta se ejecuta en el clúster**: el modelo no accede a él directamente.

> ⚠️ El texto enviado incluye datos del clúster, como logs y manifiestos. Ver [acceso-bedrock.md](acceso-bedrock.md), sección 7.

## Ver también

- [arquitectura.md](arquitectura.md): cómo funciona el agente
- [langgraph.md](langgraph.md): pasos, estado y herramientas
