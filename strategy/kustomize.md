# 🧩 Kustomize: cómo funciona y cómo actualizarlo

> Comprobado el 27 de diciembre de 2026 con Kustomize v5.8.3 (incluido en `kubectl` v1.38.0) y la versión v1.1.0 del agente.

## 1. Qué es

Kustomize junta varios ficheros YAML de Kubernetes, les aplica cambios y genera un único YAML final. **No usa plantillas:** los ficheros de partida son manifiestos normales y válidos.

Viene incluido en `kubectl`, así que no hay que instalar nada.

| Comando | Qué hace | ¿Modifica el clúster? |
|---|---|---|
| `kubectl kustomize k8s` | Muestra el YAML final | No |
| `kubectl diff -k <carpeta>` | Compara el YAML final con el clúster | No |
| `kubectl apply -k <carpeta>` | Genera el YAML y lo aplica | **Sí** |

> 🚨 **En este proyecto no uses `kubectl apply -k k8s`.** Las imágenes llevan los marcadores `REGISTRY` y `TAG`, que solo rellena `deploy.sh`. Aplicarlo directamente dejaría los pods intentando descargar una imagen que no existe.

## 2. Cómo funciona

```text
 kustomization.yaml
        │
        ▼
 1. Lee los ficheros de "resources"
 2. Ejecuta los generadores      (ConfigMaps y Secrets)
 3. Aplica las transformaciones  (parches, imágenes, etiquetas, namespace...)
 4. Ordena los objetos           (Namespaces primero, luego RBAC, etc.)
        │
        ▼
 YAML final  ──►  kubectl apply  ──►  clúster
```

Kustomize solo genera texto. No guarda estado, no consulta el clúster y no recuerda qué se aplicó antes. Por eso **no borra** lo que quitas de los ficheros (ver 5.6).

## 3. Cómo se usa en este proyecto

### 3.1 El fichero principal

`k8s/kustomization.yaml` es solo una lista de ficheros, sin transformaciones:

```yaml
apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization
resources:
  - platform/admission-policy.yaml
  - manifests/namespaces.yaml
  - manifests/rbac.yaml
  - manifests/configmap.yaml
  - manifests/networkpolicy.yaml
  - manifests/postgres.yaml
  - manifests/backend.yaml
  - manifests/frontend.yaml
  - manifests/ecr-refresh.yaml
```

El resultado son **27 objetos**:

| Fichero | Objetos |
|---|---|
| `admission-policy.yaml` | Política de admisión y su asociación |
| `namespaces.yaml` | `ai-agent` y `ai-agent-demo` |
| `rbac.yaml` | Cuenta de servicio, roles y permisos del agente |
| `configmap.yaml` | Configuración del agente |
| `networkpolicy.yaml` | 6 políticas de red |
| `postgres.yaml` | Base de datos y su Service |
| `backend.yaml`, `frontend.yaml` | Deployment y Service de cada uno |
| `ecr-refresh.yaml` | CronJob que renueva el acceso a ECR y sus permisos |

### 3.2 Lo que queda fuera, a propósito

| Elemento | Quién lo aplica | Motivo |
|---|---|---|
| `metadata-policy.yaml` | `cluster-prep.sh` | Debe existir antes de subir el límite de saltos |
| `local-path-storage.yaml` | `deploy.sh`, al principio | Otras aplicaciones pueden usar ese almacenamiento |
| `coredns-original.json` | Nadie | Es una copia de seguridad, no un manifiesto |
| Secrets | `deploy.sh` | No deben guardarse en el repositorio |

### 3.3 Qué hace `deploy.sh`

```text
 1. Aplica el almacenamiento y los namespaces
 2. Crea la contraseña de la base de datos, solo si no existe
 3. Renueva el Secret de acceso a ECR
 4. kubectl kustomize  →  sed cambia REGISTRY y TAG  →  kubectl apply
 5. Espera a que arranquen Postgres, el backend y el frontend
```

El paso 4, en el script:

```bash
kubectl kustomize "$ROOT/k8s" \
  | sed "s#image: REGISTRY/\(.*\):TAG#image: $REGISTRY/\1:$IMAGE_TAG#" \
  | kubectl apply -f -
```

`REGISTRY` se calcula a partir de tu cuenta de AWS, para no guardar su número en el repositorio. `IMAGE_TAG` viene de `scripts/config.env`.

## 4. Ver los cambios antes de aplicarlos

Hazlo siempre antes de desplegar:

```bash
source scripts/config.env
REGISTRY="$(aws sts get-caller-identity --query Account --output text).dkr.ecr.$AWS_REGION.amazonaws.com"
kubectl kustomize k8s \
  | sed "s#image: REGISTRY/\(.*\):TAG#image: $REGISTRY/\1:$IMAGE_TAG#" \
  | kubectl diff -f -
```

| Resultado | Significado |
|---|---|
| Sin salida, código 0 | El clúster ya está igual |
| Líneas `-` y `+`, código 1 | Esos son los cambios que se aplicarían |
| Código mayor que 1 | Hay un error |

> 💡 El código 1 **no es un fallo**: significa que hay diferencias. Tenlo en cuenta si usas `set -e` en un script.

## 5. Cómo actualizar

### 5.1 Resumen

| Quiero cambiar... | Edito | Después |
|---|---|---|
| El código del agente | El código y `IMAGE_TAG` | `build-push.sh` y `deploy.sh` |
| La configuración | `configmap.yaml` | `deploy.sh` y reiniciar el backend |
| Memoria, CPU, sondas | `backend.yaml` o `frontend.yaml` | `deploy.sh` |
| Permisos o red | `rbac.yaml` o `networkpolicy.yaml` | `deploy.sh` y `security-test.sh` |
| Añadir un objeto | Fichero nuevo y `kustomization.yaml` | `deploy.sh` |
| Quitar un objeto | `kustomization.yaml` | `deploy.sh` y borrarlo a mano |

### 5.2 Publicar una versión nueva

1. Sube la versión en `scripts/config.env`:

   ```bash
   export IMAGE_TAG="${IMAGE_TAG:-v1.2.0}"
   ```

2. Construye, despliega y prueba:

   ```bash
   ./scripts/build-push.sh
   ./scripts/deploy.sh
   ./scripts/smoke-test.sh
   ```

> ⚠️ Usa siempre un número nuevo. Las etiquetas de ECR son inmutables y no se pueden sobrescribir.

### 5.3 Cambiar la configuración

```bash
nano k8s/manifests/configmap.yaml
./scripts/deploy.sh
kubectl -n ai-agent rollout restart deploy/ai-agent-backend
```

**El reinicio es necesario.** El backend lee el ConfigMap como variables de entorno, solo al arrancar. Kubernetes no reinicia los pods cuando cambia un ConfigMap. La sección 6.3 explica cómo automatizarlo.

> ⚠️ Reiniciar el backend interrumpe el trabajo en curso. Los planes que esperan aprobación se conservan.

### 5.4 Cambiar un manifiesto

Edita el fichero y ejecuta `deploy.sh`. Si cambia la plantilla del pod, Kubernetes lo reinicia solo.

Algunos campos **no se pueden modificar** una vez creados, como el `selector` de un Deployment o casi todo el `volumeClaimTemplates` de un StatefulSet. En ese caso `apply` da un error y hay que recrear el objeto.

> 🚨 Antes de recrear Postgres, haz una copia de la base de datos.

### 5.5 Añadir un objeto

1. Crea el fichero, por ejemplo `k8s/manifests/mi-objeto.yaml`, e indica su `namespace`.
2. Añádelo a `resources` en `k8s/kustomization.yaml`. **Si no está en la lista, Kustomize lo ignora sin avisar.**
3. Comprueba que aparece y despliega:

   ```bash
   kubectl kustomize k8s | grep mi-objeto
   ./scripts/deploy.sh
   ```

Si es un pod nuevo en `ai-agent`, necesitará su propia NetworkPolicy: por defecto todo el tráfico está bloqueado.

### 5.6 Quitar un objeto

Quitarlo de `resources` **no lo borra del clúster**. Bórralo también a mano:

```bash
kubectl -n ai-agent delete <tipo> <nombre>
```

Lo mismo ocurre al cambiar el nombre de un objeto: se crea el nuevo y el antiguo sigue existiendo.

> ⚠️ `kubectl apply --prune` puede automatizarlo, pero también borrar de más si se configura mal. No se usa en este proyecto.

### 5.7 Volver atrás

Despliega de nuevo la versión anterior, que sigue en ECR:

```bash
IMAGE_TAG=v1.0.1 ./scripts/deploy.sh
```

Esto cambia **solo las imágenes**. Para recuperar también los manifiestos anteriores hace falta tenerlos en git, y el repositorio todavía no tiene ningún commit.

> ⚠️ Volver de v1.1.0 a v1.0.1 no se ha probado. v1.1.0 usa una versión más nueva de LangGraph, que puede haber cambiado las tablas de la base de datos. Hay una copia anterior a la actualización en `~/ai-agent-backups/`.

## 6. Funciones útiles que hoy no se usan

Los ejemplos de esta sección se han probado al generar el YAML, pero **no están aplicados** en el proyecto.

### 6.1 Overlays: varios entornos

Un *overlay* parte de una base común y cambia solo lo que es distinto en cada entorno.

```text
k8s/
├── base/                    los manifiestos actuales
│   └── kustomization.yaml
└── overlays/
    ├── dev/kustomization.yaml
    └── prod/
        ├── kustomization.yaml
        └── config.yaml
```

`overlays/prod/kustomization.yaml`:

```yaml
apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization
resources:
  - ../../base
images:
  - name: REGISTRY/ai-agent-backend
    newName: <cuenta>.dkr.ecr.eu-west-1.amazonaws.com/ai-agent-backend
    newTag: v1.2.0
patches:
  - path: config.yaml
  - target: {kind: Deployment, name: ai-agent-backend}
    patch: |-
      - op: replace
        path: /spec/template/spec/containers/0/resources/limits/memory
        value: 1Gi
```

`overlays/prod/config.yaml`:

```yaml
apiVersion: v1
kind: ConfigMap
metadata: {name: ai-agent-config, namespace: ai-agent}
data:
  MODEL_EFFORT: high
  LOG_LEVEL: DEBUG
```

El resultado cambia solo esos valores; el resto de la base queda igual. La imagen se actualiza en el Deployment **y** en el CronJob que también la usa.

Hay dos tipos de parche:

| Tipo | Cuándo usarlo |
|---|---|
| **Fusión** (`config.yaml`) | Cambiar o añadir campos. Es el más legible. |
| **JSON 6902** (`op: replace`) | Cambios en una posición exacta, sobre todo en listas |

> ⚠️ Si mueves los manifiestos a `base/`, actualiza también las rutas de `deploy.sh`, `cluster-prep.sh` y `teardown.sh`.

### 6.2 `images` en lugar de `sed`

El bloque `images` hace lo mismo que el `sed` de `deploy.sh`, pero entiende el YAML en lugar de buscar texto. El inconveniente es que el número de cuenta quedaría escrito en el fichero, o habría que generarlo al desplegar. Por eso hoy se usa `sed`.

### 6.3 `configMapGenerator`: reinicio automático

Añade al nombre del ConfigMap un código calculado a partir de su contenido, y actualiza las referencias:

```yaml
configMapGenerator:
  - name: ai-agent-config
    namespace: ai-agent
    literals:
      - AWS_REGION=eu-west-1
      - MODEL_EFFORT=medium
      # ...y el resto de variables
```

```text
MODEL_EFFORT=medium  →  ai-agent-config-<código A>
MODEL_EFFORT=high    →  ai-agent-config-<código B>
```

Al cambiar el nombre, cambia la plantilla del pod y Kubernetes lo reinicia solo. Así desaparece el paso manual de 5.3. A cambio, los ConfigMaps antiguos se acumulan y hay que borrarlos de vez en cuando.

### 6.4 `secretGenerator`

No se recomienda aquí: obligaría a tener las contraseñas en un fichero. El método actual genera la contraseña al desplegar y solo la guarda en Kubernetes.

### 6.5 Cuidado con `namespace`

La opción `namespace:` cambia el namespace de **todos** los objetos. Este proyecto usa tres (`ai-agent`, `ai-agent-demo` y `default`), con permisos distintos en cada uno. Al probarla, Kustomize falla con `namespace transformation produces ID conflict`.

## 7. Actualizar la herramienta Kustomize

### Versiones actuales

```bash
kubectl version
```

| Componente | Versión |
|---|---|
| `kubectl` | v1.38.0 |
| Kustomize incluido | v5.8.3, la última publicada |
| Servidor de Kubernetes | v1.35.2 |

**No hace falta actualizar Kustomize ahora.** La versión incluida cambia solo al actualizar `kubectl`.

> ⚠️ Kubernetes admite una diferencia de **una** versión menor entre `kubectl` y el servidor. Aquí hay tres. Los despliegues han funcionado, pero conviene usar un `kubectl` 1.34, 1.35 o 1.36, o actualizar el clúster. Con otro `kubectl`, la versión de Kustomize también cambia.

### Cómo hacerlo con seguridad

1. Guarda el resultado actual:

   ```bash
   kubectl kustomize k8s > /tmp/antes.yaml
   ```

2. Actualiza `kubectl`, o instala Kustomize por separado desde sus [versiones oficiales](https://github.com/kubernetes-sigs/kustomize/releases).
3. Compara:

   ```bash
   kubectl kustomize k8s > /tmp/despues.yaml
   diff /tmp/antes.yaml /tmp/despues.yaml && echo "Sin cambios"
   ```

4. Si hay diferencias, revísalas antes de desplegar.

El binario `kustomize` independiente solo compensa si quieres fijar su versión o usar órdenes como `kustomize edit set image`.

### Campos antiguos

Si copias ejemplos de internet, evita estos campos:

| Obsoleto | Usa |
|---|---|
| `bases` | `resources` |
| `patchesStrategicMerge`, `patchesJson6902` | `patches` |
| `commonLabels` | `labels` |
| `vars` | `replacements` |

Este proyecto no usa ninguno. Ten especial cuidado con `commonLabels`: también cambia los selectores, que no se pueden modificar en un Deployment ya creado.

## 8. Problemas frecuentes

| Síntoma | Causa | Solución |
|---|---|---|
| `InvalidImageName` o `ErrImagePull` con `REGISTRY` en el nombre | Se aplicó sin rellenar `REGISTRY` y `TAG` | `./scripts/deploy.sh` |
| `ImagePullBackOff` | La versión no está en ECR o el acceso caducó | `build-push.sh`, y después `deploy.sh` |
| Cambié el ConfigMap y no pasa nada | El backend no se reinició | `rollout restart` |
| Un fichero nuevo no se aplica | No está en `resources` | Añádelo |
| Borré un fichero y el objeto sigue ahí | Kustomize no borra | `kubectl delete` |
| `may not add resource with an already registered id` | Objeto repetido | Quita el duplicado |
| `field is immutable` | El campo no admite cambios | Recrea el objeto |

## 9. Kustomize o Helm

| | Kustomize | Helm |
|---|---|---|
| Método | Cambios sobre YAML normal | Plantillas con variables |
| Instalación | Incluido en `kubectl` | Programa aparte |
| Borra lo que ya no está | No | Sí |
| Volver atrás | Manual, con git | `helm rollback` |
| Más adecuado para | Aplicaciones propias | Distribuir software a terceros |

Para este proyecto Kustomize es suficiente: hay una sola aplicación y un solo entorno. Si añades más entornos, el siguiente paso natural son los overlays.

---

📎 Relacionado: [Acceso a Bedrock](acceso-bedrock.md) · [Red y Cilium](red-cilium-dos-instancias.md)
