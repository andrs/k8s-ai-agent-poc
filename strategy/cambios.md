# 🔁 Cómo hacer un cambio y desplegarlo

> Escrito el 27 de diciembre de 2026, a partir de `README.md` y de los scripts `build-push.sh`, `deploy.sh` y `security-test.sh`. La versión de referencia es la v1.5.1.
> Los comandos son relativos a la raíz del repositorio.

## 1. Resumen

```text
 1. Rama nueva            git checkout -b <nombre>
 2. Cambio + tests        agent-backend/tests/
 3. Versión nueva         IMAGE_TAG en scripts/config.env
 4. Build y push          ./scripts/build-push.sh      (tests, imágenes, ECR)
 5. Despliegue            ./scripts/deploy.sh           (manifiestos, rollout)
 6. Verificación          security-test.sh, smoke-test.sh y una pregunta real
 7. Commit y pull request
```

Hay **dos caminos**, según qué cambies:

| Qué cambias | Camino | ¿Imagen nueva? |
|---|---|---|
| Código de `agent-backend/` o `agent-interface/` | Pasos 1 a 7 completos | Sí |
| Dependencias (`requirements.txt`, `package.json`) | Pasos 1 a 7 completos | Sí |
| Solo `k8s/` (manifiestos, RBAC, políticas) | Pasos 1, 5, 6 y 7 | No |
| Solo `scripts/config.env` o `configmap.yaml` | Pasos 1, 5 (y reinicio), 6 y 7 | No |

## 2. Antes de empezar

- Comprueba el clúster al que apuntas: `kubectl config current-context`.
- Tienes que tener `kubectl` con permisos de administrador, AWS CLI con acceso a ECR y `sudo` para Docker.
- Revisa qué versión está desplegada: `kubectl -n ai-agent get deploy -o jsonpath='{.items[0].spec.template.spec.containers[0].image}'`.

## 3. Crear una rama

```bash
git checkout main && git pull
git checkout -b nombre-del-cambio
```

Nunca cambies `main` directamente. Así el código que se despliega queda registrado en un commit.

## 4. Hacer el cambio

### 4.1 Código del agente

Añade o actualiza tests en `agent-backend/tests/`. Los tests usan un clúster simulado y un modelo simulado: no llaman a Bedrock ni tocan el clúster real.

Si cambias **lo que el agente puede escribir**, mantén en sintonía estos tres sitios:

| Dónde | Qué |
|---|---|
| `agent-backend/app/tools/kube.py` (`WRITABLE_KINDS`) | Los tipos de objeto que el agente puede escribir |
| `k8s/manifests/rbac.yaml` | Los permisos RBAC de esos tipos |
| `k8s/platform/admission-policy.yaml` | Los límites que aplica el servidor |

Si no coinciden, el agente propondrá cambios que el clúster rechazará, o al revés.

### 4.2 Configuración

Los valores de `k8s/manifests/configmap.yaml` (modelo, nivel de esfuerzo, namespaces escribibles, registro de llamadas) no necesitan imagen nueva.

### 4.3 Dependencias

Si cambias una versión, comprueba los cambios de paquetes antes de desplegar:

```bash
sudo docker build -q --target test -t kubecheck-test agent-backend
sudo docker run --rm --network none kubecheck-test pip check
```

## 5. Probar en local

```bash
sudo docker build --target test -t kubecheck-test agent-backend
sudo docker run --rm --network none kubecheck-test
```

Debe acabar con todos los tests en verde. `build-push.sh` repite esta prueba antes de subir nada, así que si falla aquí, fallará también ahí.

## 6. Subir la versión

En `scripts/config.env`:

```bash
export IMAGE_TAG="${IMAGE_TAG:-v1.5.2}"   # la versión nueva
```

> ⚠️ ECR no permite sobrescribir etiquetas. Si la etiqueta ya existe, `build-push.sh` falla. Para ver las existentes:
> ```bash
> aws ecr describe-images --repository-name ai-agent-backend --query 'imageDetails[].imageTags[]' --output text
> ```

## 7. Construir, subir y desplegar

```bash
./scripts/build-push.sh     # tests, build y push de backend y frontend a ECR
./scripts/deploy.sh         # Secrets, manifiestos y espera al rollout
```

Qué hace cada uno:

| Script | Hace | Cambia el clúster |
|---|---|---|
| `build-push.sh` | Ejecuta los tests, construye las imágenes y las sube a ECR | No |
| `deploy.sh` | Crea los Secrets si faltan, aplica los manifiestos, renueva el acceso a ECR y espera a que los pods estén listos | **Sí** |

`deploy.sh` es idempotente: se puede ejecutar varias veces. Lo que cambia en el clúster es lo que difiere de `k8s/`.

### 7.1 Solo cambió la configuración

`deploy.sh` aplica el ConfigMap, pero **los pods no lo recargan**. Hay que reiniciar el backend:

```bash
./scripts/deploy.sh
kubectl -n ai-agent rollout restart deploy/ai-agent-backend
```

El reinicio corta las sesiones en curso.

### 7.2 Quitar un objeto

`deploy.sh` **no borra** los objetos que quitas de `k8s/`. Bórralos a mano:

```bash
kubectl -n ai-agent delete <tipo>/<nombre>
```

## 8. Verificar

### 8.1 Límites de permisos

```bash
./scripts/security-test.sh
```

Comprueba 33 límites suplantando la cuenta del agente, y crea un pod temporal en `default` que se borra al final. **Hay que ejecutarlo tras cualquier cambio en RBAC, políticas o red.**

### 8.2 Prueba de extremo a extremo

```bash
./scripts/smoke-test.sh
```

Rompe dos cargas de trabajo de `ai-agent-demo` (un pod pendiente y una imagen mala), pide al agente que las arregle, aprueba los planes y comprueba el resultado. **Llama a Bedrock y tiene coste**, y deja sus cambios en ese namespace, que borra al terminar.

### 8.3 Pregunta real

Desde la interfaz, o con una petición a la API, pide una pregunta de solo lectura, por ejemplo: *«How many nodes are Ready? Answer only, do not change anything.»* Comprueba que la respuesta es correcta y que aparece una puntuación en `agent_responses` si la evaluación está activa.

### 8.4 Logs

```bash
kubectl -n ai-agent get pods
kubectl -n ai-agent logs deploy/ai-agent-backend | grep -cE '"level": "ERROR"|Traceback'   # debe ser 0
```

## 9. Commit y pull request

```bash
git status                        # revisa qué cambió
git add <ficheros concretos>      # nunca git add -A sin mirar
git commit -m "descripción clara del cambio"
git push -u origin nombre-del-cambio
gh pr create --title "..." --body "..."
```

Qué no subir:

- Ficheros con secretos o credenciales (`.env`, claves).
- Ficheros sueltos del entorno de trabajo.
- Copias de bases de datos (`~/ai-agent-backups/` está fuera del repositorio, y así debe seguir).

El pull request debe explicar **qué cambió, por qué, la versión desplegada y cómo se verificó**.

## 10. Volver atrás

Si la versión nueva falla, despliega la anterior. Sus imágenes siguen en ECR:

```bash
# En scripts/config.env, pon IMAGE_TAG a la versión anterior
./scripts/deploy.sh
```

Si cambió el esquema de la base de datos (por ejemplo, al actualizar LangGraph), volver atrás puede no ser suficiente: restaura antes la copia previa. Ver [postgres.md](postgres.md), sección 6.3.

## 11. Lista de comprobación

- [ ] Rama nueva, no `main`
- [ ] Tests añadidos o actualizados, y en verde
- [ ] `WRITABLE_KINDS`, RBAC y políticas coherentes, si cambió lo que el agente escribe
- [ ] `IMAGE_TAG` subido, si hay imagen nueva
- [ ] `build-push.sh` y `deploy.sh` sin errores
- [ ] Reinicio del backend, si solo cambió la configuración
- [ ] `security-test.sh` con 33 de 33
- [ ] `smoke-test.sh` en verde, si el cambio afecta al diagnóstico o a los arreglos
- [ ] Pregunta real respondida correctamente
- [ ] Commit y pull request con la versión desplegada

## Ver también

- [entorno.md](entorno.md): crear y destruir el entorno
- [postgres.md](postgres.md): copias y restauración
- [kustomize.md](kustomize.md): cómo se aplican los manifiestos
