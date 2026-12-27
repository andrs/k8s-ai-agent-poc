# 🏗️ Entorno: cómo se crean y se destruyen los objetos de la PoC

> Escrito el 27 de diciembre de 2026 a partir de los scripts y del estado del clúster, con la versión v1.2.1 del agente.
> `build-push.sh` y `deploy.sh` se han ejecutado con esta versión. `aws-setup.sh`, `cluster-prep.sh` y `teardown.sh` se han revisado leyendo su código, **sin volver a ejecutarlos**.
> Los identificadores reales aparecen como `<cuenta>`, `<instancia-worker>`, etc.

## 1. Resumen

| Quiero... | Comando | Sección |
|---|---|---|
| Crear todo desde cero | `aws-setup.sh` → `cluster-prep.sh` → `build-push.sh` → `deploy.sh` | 3 |
| Publicar una versión nueva | Subir `IMAGE_TAG`, `build-push.sh` → `deploy.sh` | 4 |
| Crear o borrar un laboratorio | Pedírselo al agente | 5 |
| Parar el agente sin perder datos | `kubectl scale` a 0 | 6.1 |
| Reinstalar solo la aplicación | Borrar el namespace `ai-agent` y `deploy.sh` | 6.2 |
| Destruir todo | `teardown.sh` | 7 |

Los scripts **no crean** el clúster, las instancias EC2, la VPC ni Cilium: tienen que existir antes, y tampoco se destruyen.

## 2. Antes de empezar

- `kubectl` con permisos de administrador. Comprueba a qué clúster apuntas: `kubectl config current-context`.
- AWS CLI con permisos sobre IAM, EC2 y ECR, y acceso al modelo en Bedrock.
- Docker (los scripts usan `sudo docker`), Python 3 y OpenSSL.
- Un nodo llamado `worker`. Varios scripts usan ese nombre.
- `scripts/config.env` con tus valores: `WORKER_INSTANCE_ID`, `NODE_SG`, `AWS_REGION` e `IMAGE_TAG`.

> ⚠️ `AWS_REGION` y `MODEL_ID` están también en `k8s/manifests/configmap.yaml`, y la región además en `ecr-refresh.yaml`. Si los cambias, hazlo en todos los sitios.

## 3. Crear el entorno

El orden importa:

```text
 1. aws-setup.sh      AWS: red, rol IAM, repositorios ECR
        ▼
 2. cluster-prep.sh   Clúster: protege las credenciales del nodo y arregla el DNS
        ▼
 3. build-push.sh     Tests, construcción y subida de imágenes a ECR
        ▼
 4. deploy.sh         Secrets, manifiestos y espera al arranque
```

```bash
./scripts/aws-setup.sh
./scripts/cluster-prep.sh
./scripts/build-push.sh
./scripts/deploy.sh
```

Todos se pueden repetir, salvo `build-push.sh`: ECR rechaza volver a subir contenido distinto con una etiqueta ya usada.

### 3.1 `aws-setup.sh`: objetos de AWS

| Objeto | Nombre | Para qué |
|---|---|---|
| 3 reglas en el grupo de seguridad | UDP 8472, TCP 4240, ICMP 8 | Tráfico de Cilium entre nodos |
| 2 repositorios ECR | `ai-agent-backend`, `ai-agent-frontend` | Imágenes, con etiquetas inmutables |
| Rol IAM y su política | `ai-agent-node` / `ai-agent` | Invocar el modelo y descargar de ECR |
| Perfil de instancia | `ai-agent-node` | Asocia el rol a la instancia `worker` |

Se puede ejecutar por partes: `aws-setup.sh network`, `ecr` o `iam`. Si el worker ya tiene otro perfil de instancia, el script se detiene y no lo sustituye.

### 3.2 `cluster-prep.sh`: preparación del clúster

1. Crea la política de Cilium `deny-ec2-metadata`: solo los pods de `ai-agent` llegan a las credenciales del nodo.
2. Sube a 3 el límite de saltos de metadatos del worker. Va después de la política, para no exponer las credenciales a otros pods.
3. Cambia el DNS de CoreDNS a `169.254.169.253` y guarda la configuración original en `k8s/platform/coredns-original.json`.

> ⚠️ El paso 3 solo hace falta si el rango de los pods oculta el DNS de la VPC. Más detalle en [red-cilium-dos-instancias.md](red-cilium-dos-instancias.md).

### 3.3 `build-push.sh`: imágenes

Ejecuta los tests del backend, construye las dos imágenes y las sube con la etiqueta `IMAGE_TAG`. Si un test falla, no se sube nada.

### 3.4 `deploy.sh`: objetos de Kubernetes

**Creados directamente por el script**

| Objeto | Detalle |
|---|---|
| Almacenamiento `local-path` | Namespace, StorageClass, provisionador y sus permisos |
| Secret `ai-agent-db` | Contraseña aleatoria. Solo se crea si no existe |
| Secret `ai-agent-registry` | Acceso a ECR. Se renueva en cada despliegue y cada 8 horas |

**Creados a partir de `k8s/`** (ver [kustomize.md](kustomize.md))

| Ámbito | Objetos |
|---|---|
| Todo el clúster | Namespaces `ai-agent` y `ai-agent-demo` |
| Todo el clúster | ClusterRoles `ai-agent-read`, `ai-agent-write`, `ai-agent-lab` y `ai-agent-lab-setup` |
| Todo el clúster | ClusterRoleBindings `ai-agent-read` y `ai-agent-lab-setup` |
| Todo el clúster | Políticas de admisión `ai-agent-guardrails` y `ai-agent-labs`, con sus asociaciones |
| `default` y `ai-agent-demo` | RoleBinding `ai-agent-write` |
| `ai-agent` | Deployments y Services del backend y del frontend |
| `ai-agent` | StatefulSet y Service de Postgres, con un volumen de 5 GiB |
| `ai-agent` | CronJob `ecr-refresh`, con su cuenta, Role y RoleBinding |
| `ai-agent` | ConfigMap `ai-agent-config`, cuenta `ai-agent` y 6 NetworkPolicies |

### 3.5 Comprobar el resultado

```bash
kubectl -n ai-agent get pods,pvc          # todo Running y Bound
./scripts/security-test.sh                # límites de permisos; crea y borra un pod temporal en default
./scripts/smoke-test.sh                   # prueba completa; llama a Bedrock y tiene coste
```

Para abrir la interfaz:

```bash
kubectl -n ai-agent port-forward svc/ai-agent-frontend 3000:3000
```

## 4. Actualizar

```bash
nano scripts/config.env        # sube IMAGE_TAG
./scripts/build-push.sh
./scripts/deploy.sh
```

- Si solo cambias `configmap.yaml`, ejecuta `deploy.sh` y después `kubectl -n ai-agent rollout restart deploy/ai-agent-backend`.
- El reinicio del backend corta las sesiones en curso.
- Quitar un objeto de `k8s/` **no lo borra** del clúster: hay que borrarlo a mano.

## 5. Laboratorios `cka-*`

No los crean los scripts, sino el agente, cuando apruebas su plan:

> Monta un laboratorio CKA con cuatro releases de Helm en namespaces distintos.

| Objeto, en cada laboratorio | Detalle |
|---|---|
| Namespace `cka-*` | Con la etiqueta `kubecheck/lab=true` |
| RoleBinding `ai-agent-lab` | Permisos del agente, solo en ese namespace |
| Release de Helm | Sus objetos y un Secret `sh.helm.release.v1.*` por revisión |
| Ejercicios de RBAC | ServiceAccounts, Roles y RoleBindings, si el escenario los pide |

Qué permisos tiene el agente ahí, y cómo darlos a un namespace que ya existe: [arquitectura.md](arquitectura.md), sección 4.1.

```bash
kubectl get ns -l kubecheck/lab=true      # ver los laboratorios
```

Para destruirlos, pídeselo al agente o bórralos tú:

```bash
kubectl delete ns <cka-nombre>            # uno
kubectl delete ns -l kubecheck/lab=true   # TODOS los laboratorios
```

## 6. Parar o reinstalar sin destruir todo

### 6.1 Parar y arrancar

```bash
# Parar: conserva la base de datos y la configuración
kubectl -n ai-agent scale deploy/ai-agent-frontend deploy/ai-agent-backend --replicas=0
kubectl -n ai-agent scale statefulset/ai-agent-postgres --replicas=0

# Arrancar
./scripts/deploy.sh
```

Arranca con `deploy.sh`, porque también renueva el acceso a ECR. Esto no reduce el coste de las instancias EC2, que siguen encendidas.

### 6.2 Reinstalar la aplicación

> 🚨 Borra el historial de conversaciones y la contraseña de la base de datos. Haz antes la copia de 7.1 si quieres conservarlo.

```bash
kubectl delete ns ai-agent
./scripts/deploy.sh
```

No hace falta repetir `aws-setup.sh`, `cluster-prep.sh` ni `build-push.sh`: las imágenes siguen en ECR.

## 7. Destruir el entorno

> 🚨 No se puede deshacer. Se pierden la base de datos, las imágenes de ECR, **todos** los laboratorios y todo lo que haya en `ai-agent-demo`, aunque no lo creara el agente.

### 7.1 Antes

```bash
kubectl config current-context                       # ¿es el clúster correcto?
kubectl get ns -l kubecheck/lab=true                 # laboratorios que se perderán
kubectl -n ai-agent-demo get all                     # contenido que se perderá

# Copia de la base de datos (opcional; contiene las conversaciones)
mkdir -p ~/ai-agent-backups
kubectl -n ai-agent exec ai-agent-postgres-0 -- pg_dump -U ai_agent ai_agent \
  | gzip > ~/ai-agent-backups/copia-$(date +%F).sql.gz
```

### 7.2 Ejecutar

```bash
./scripts/teardown.sh              # muestra qué borra y pide escribir "delete"
./scripts/teardown.sh --network    # además revierte la red (ver aviso)
```

`--yes` omite la pregunta.

> 🚨 `--network` quita las reglas de Cilium y restaura el CoreDNS original. **Rompe la red entre nodos y el DNS externo de todo el clúster**, no solo los del agente. Úsalo únicamente si vas a eliminar también el clúster.

### 7.3 Orden de destrucción

```text
 1. RoleBinding del agente en default
 2. Namespaces ai-agent y ai-agent-demo   (incluye base de datos y Secrets)
 3. Namespaces de laboratorio cka-*
 4. ClusterRoles, asociaciones y políticas de admisión
 5. Etiqueta "type" del nodo worker
 6. Almacenamiento local-path             (solo si ningún volumen lo usa)
 7. Rol IAM desasociado del worker y límite de saltos a 2
 8. Política deny-ec2-metadata
 9. Rol y perfil IAM, y repositorios ECR con sus imágenes
10. Con --network: CoreDNS y reglas del grupo de seguridad
```

El rol se desasocia (7) antes de quitar la política (8), para que ningún otro pod pueda usar sus credenciales entretanto.

### 7.4 Lo que no se borra

| Queda | Cómo quitarlo |
|---|---|
| Reglas de red y cambio de CoreDNS | `teardown.sh --network`, con el aviso de 7.2 |
| Objetos que el agente creó en `default` | A mano |
| Etiquetas de nodo que puso el agente, salvo `type` | `kubectl label node <nodo> <clave>-` |
| `local-path`, si otra aplicación lo usa | A mano, cuando deje de usarse |
| Copias en `~/ai-agent-backups/` e imágenes locales de Docker | A mano |
| Clúster, instancias EC2, VPC y Cilium | Fuera de esta PoC. **Siguen generando coste** |

### 7.5 Comprobar que no queda nada

```bash
source scripts/config.env
kubectl get ns,clusterrole,clusterrolebinding,validatingadmissionpolicy,validatingadmissionpolicybinding -o name \
  | grep -E 'ai-agent|/cka-'                                    # sin resultados
kubectl get ccnp deny-ec2-metadata                              # NotFound
aws iam get-role --role-name "$NODE_ROLE"                       # NoSuchEntity
aws ecr describe-repositories --repository-names "$BACKEND_REPO" "$FRONTEND_REPO"   # RepositoryNotFoundException
```

## 8. Problemas frecuentes

| Síntoma | Causa probable | Solución |
|---|---|---|
| `build-push.sh` falla con `tag ... immutable` | La etiqueta ya existe en ECR | Sube `IMAGE_TAG` |
| Pods en `ImagePullBackOff` | Acceso a ECR caducado o imagen sin subir | `deploy.sh`; si sigue, revisa `IMAGE_TAG` |
| Imagen `REGISTRY/...:TAG` en un pod | Se usó `kubectl apply -k k8s` | Ejecuta `deploy.sh` |
| `worker already has a different profile` | El nodo tiene otro rol IAM | Decide qué rol debe llevar; el script no lo cambia |
| Un namespace se queda en `Terminating` | Un objeto tiene un finalizer pendiente | `kubectl describe ns <nombre>` indica cuál |
| `teardown.sh` se interrumpe a medias | Un paso falló o agotó el tiempo | Corrige la causa y vuelve a ejecutarlo |
