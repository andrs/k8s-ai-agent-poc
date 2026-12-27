# 🌐 Problemas de red con Cilium en el clúster de dos instancias

> Diagnóstico y solución del 27 de diciembre de 2026.
> Los identificadores reales aparecen como `<sg-nodos>`, `<instancia-worker>`, etc.

## 1. Resumen

El agente no podía llamar a Bedrock por **tres** problemas de red independientes. Cada uno ocultaba al siguiente.

| # | Síntoma | Causa | Solución |
|---|---|---|---|
| 1 | Los pods de `worker` no tenían DNS | El security group bloqueaba el túnel de Cilium entre nodos | Abrir UDP 8472, TCP 4240 e ICMP entre nodos |
| 2 | No se resolvían dominios externos | El rango de pods se solapa con la VPC y oculta su DNS | CoreDNS consulta `169.254.169.253` |
| 3 | Los pods no obtenían credenciales IAM | La respuesta de IMDS solo permitía 2 saltos | Subir el límite a 3, bloqueando antes a los demás pods |

> ⚠️ El solapamiento del problema 2 **sigue existiendo**. Lo que se arregló es el DNS. Ver la sección 7.

## 2. El entorno

| Elemento | Valor |
|---|---|
| Clúster | kubeadm v1.35.2 sobre EC2, sin EKS |
| VPC | `10.0.0.0/16` |
| Subredes de la VPC | `10.0.10.0/24`, `10.0.20.0/24`, `10.0.110.0/24` |
| Cilium | 1.20.3, túnel VXLAN, con kube-proxy |
| Rango de pods de Cilium | `10.0.0.0/8`, un `/24` por nodo |

| Nodo | IP en la VPC | Rango de sus pods |
|---|---|---|
| `cp` | `10.0.110.157` | `10.0.0.0/24` |
| `worker` | `10.0.110.127` | `10.0.1.0/24` |

```text
                       VPC 10.0.0.0/16
 ┌──────────────────────┐            ┌──────────────────────┐
 │ cp                   │   VXLAN    │ worker               │
 │ 10.0.110.157         │◄──────────►│ 10.0.110.127         │
 │ pods: 10.0.0.0/24    │  UDP 8472  │ pods: 10.0.1.0/24    │
 └──────────────────────┘            └──────────────────────┘

 DNS de la VPC: 10.0.0.2   ← cae dentro del rango de pods de cp
```

En un clúster gestionado, estos detalles suelen venir resueltos. En uno manual, la red de AWS y la de Cilium se configuran por separado y nadie avisa si no encajan.

## 3. Problema 1: los nodos no se comunicaban

### Síntoma

Cilium solo veía uno de los dos nodos:

```text
Cluster health:   1/2 reachable
```

Los dos pods de CoreDNS estaban en `cp`, así que los pods de `worker` se quedaban sin DNS, incluso para nombres internos.

### Causa

Cilium envía el tráfico entre nodos dentro de un túnel VXLAN, por **UDP 8472**. El security group tenía reglas TCP y UDP con el puerto `0`:

```text
udp  0  0  10.0.0.0/16
tcp  0  0  10.0.0.0/16
```

En AWS, el puerto `0` significa **solo el puerto 0**, no "todos los puertos". Es un error fácil de cometer, porque en las reglas con protocolo `-1` sí se permite todo.

### Solución

Tres reglas cuyo origen es el propio security group, de modo que solo se aplican entre sus miembros:

| Protocolo | Puerto | Uso |
|---|---|---|
| UDP | 8472 | Túnel VXLAN |
| TCP | 4240 | Comprobación de salud de Cilium |
| ICMP | echo | Comprobación de salud de Cilium |

```bash
./scripts/aws-setup.sh network
```

Resultado: `2/2 reachable`.

## 4. Problema 2: el DNS externo no respondía

### Síntoma

Con los nodos ya comunicados, los nombres internos funcionaban, pero los externos no. En los logs de CoreDNS:

```text
read udp 10.0.0.210:40115->10.0.0.2:53: i/o timeout
```

### Causa

El DNS de una VPC está en su dirección base más dos: aquí, `10.0.0.2`. Pero Cilium reparte a los pods direcciones de `10.0.0.0/8`, que contiene toda la VPC, y a `cp` le tocó `10.0.0.0/24`.

Por tanto, para Cilium `10.0.0.2` es una dirección de pod situada en `cp`. Su tabla interna lo confirma:

```text
10.0.0.2 maps to identity ... tunnelendpoint=10.0.110.157 flags=hastunnel
```

El paquete nunca salía hacia la VPC: se quedaba en la red de pods, donde nadie usa esa IP.

**Por qué no se notaba en los nodos:** el sistema operativo de `worker` tiene una ruta propia a `10.0.0.2`. El DNS funcionaba desde el nodo y fallaba solo desde los pods.

### Prueba

La misma consulta (el endpoint de Bedrock) desde un pod en cada nodo:

| Servidor DNS | Desde `cp` | Desde `worker` |
|---|---|---|
| `10.0.0.2` | ❌ Tiempo agotado | ❌ Tiempo agotado |
| `169.254.169.253` | ✅ 8 respuestas | ✅ 8 respuestas |

### Solución

AWS ofrece el mismo servicio DNS en la dirección link-local `169.254.169.253`, que no entra en conflicto con `10.0.0.0/8`. Solo cambia una línea de CoreDNS:

```diff
-    forward . /etc/resolv.conf {
+    forward . 169.254.169.253 {
```

`cluster-prep.sh` guarda antes el original en `k8s/platform/coredns-original.json` y reinicia CoreDNS. El cambio beneficia a todos los pods del clúster.

## 5. Problema 3: los pods no obtenían credenciales IAM

### Síntoma

Ya con DNS, boto3 no encontraba credenciales. Una petición sin token a IMDS sí respondía desde el pod (`401`), pero la que pide el token se quedaba sin respuesta.

### Causa

IMDSv2 funciona en dos pasos: primero se pide un token con `PUT` y luego se usan los datos con `GET`. AWS limita cuántos saltos puede dar **la respuesta del `PUT`**, para que las credenciales no salgan de la instancia. El límite era 2.

El camino de Cilium hasta el pod consume un salto más, y el paquete se descartaba al llegar. Los contadores de Cilium lo mostraban:

```text
REASON         DIRECTION   PACKETS   FILE
TTL exceeded   INGRESS     16        bpf_host.c
```

La diferencia entre `PUT` y `GET` fue la pista: descartaba un bloqueo de red o de políticas, porque entonces habrían fallado los dos.

### Solución

Subir el límite amplía quién puede llegar a las credenciales del nodo, así que **el orden importa**:

1. Aplicar la política de Cilium `deny-ec2-metadata`, que bloquea IMDS a los pods de fuera de `ai-agent`.
2. Comprobar que Cilium la acepta. Si no, el script se detiene.
3. Solo entonces, subir el límite de 2 a 3 en `worker`.

```bash
aws ec2 modify-instance-metadata-options --instance-id <instancia-worker> \
  --http-put-response-hop-limit 3 --http-tokens required --http-endpoint enabled
```

IMDSv2 sigue siendo obligatorio. `cp` no se modificó.

> ⚠️ Los pods con `hostNetwork` no están cubiertos por esa política.

## 6. Estado comprobado

| Comprobación | Resultado |
|---|---|
| Salud de Cilium | ✅ 2/2 nodos |
| CoreDNS | ✅ 2 pods `Running`, ahora ambos en `worker` |
| Nombre interno desde el backend | ✅ Resuelve |
| Endpoint de Bedrock desde el backend | ✅ Resuelve |
| Credenciales del rol desde el backend | ✅ `ai-agent-node` |
| Llamada real a Bedrock | ✅ HTTP 200 |
| IMDS desde un pod de `default` | ✅ Bloqueado |

### Repetir las comprobaciones

```bash
# Cilium ve los dos nodos
kubectl -n kube-system exec ds/cilium -c cilium-agent -- cilium-dbg status | grep "Cluster health"

# CoreDNS en marcha y con el servidor correcto
kubectl -n kube-system get pods -l k8s-app=kube-dns -o wide
kubectl -n kube-system get cm coredns -o jsonpath='{.data.Corefile}' | grep forward

# DNS externo desde el pod del agente
kubectl -n ai-agent exec deploy/ai-agent-backend -- python -c \
  "import socket; print(socket.gethostbyname('bedrock-runtime.eu-west-1.amazonaws.com'))"

# Credenciales del rol
kubectl -n ai-agent exec deploy/ai-agent-backend -- python -c \
  "import boto3; print(boto3.client('sts', region_name='eu-west-1').get_caller_identity()['Arn'])"

# Límites de seguridad, incluido el bloqueo de IMDS
./scripts/security-test.sh
```

> 💡 La salud de Cilium se actualiza cada minuto y medio, aproximadamente. Tras un cambio, espera antes de repetir la prueba.

## 7. Qué queda pendiente

### 7.1 El solapamiento de direcciones

Los pods no pueden llegar a ninguna máquina de la VPC cuya IP esté en el rango de pods de un nodo.

| Situación | Efecto |
|---|---|
| **Hoy** | Los rangos en uso, `10.0.0.0/24` y `10.0.1.0/24`, no coinciden con ninguna subred. Solo afectaba al DNS. |
| **Al añadir nodos** | Cada nodo recibe otro `/24` de `10.0.0.0/8`. Si le toca `10.0.10.0/24`, `10.0.20.0/24` o `10.0.110.0/24`, chocará con una subred real. |
| **Al crear subredes** | Una subred nueva en `10.0.0.0/24` o `10.0.1.0/24` sería inalcanzable desde los pods. |

La red de Services (`10.96.x.x`) también está dentro de `10.0.0.0/8`.

> 🚨 El peor caso es `10.0.110.0/24`, la subred de los propios nodos. Corrige el rango **antes** de ampliar el clúster.

### 7.2 Terraform y los cambios hechos a mano

El security group se creó con **Terraform**. CloudTrail muestra esta secuencia (hora UTC):

| Hora | Origen | Cambio |
|---|---|---|
| 08:50 | Terraform | Crea el grupo, con las reglas de puerto `0` |
| 09:29 | `aws-setup.sh` | Añade UDP 8472, TCP 4240 e ICMP entre nodos |
| 09:35 | Terraform | Añade UDP 8472 y TCP 8472 desde `10.0.0.0/16` |

- **UDP 8472 está permitido dos veces.** No causa problemas, pero basta con una regla.
- **TCP 8472 sobra:** VXLAN solo usa UDP.
- **Las reglas con puerto `0` tampoco aportan nada** y se pueden quitar.
- **TCP 4240 e ICMP solo existen por el script.** Conviene pasarlos a Terraform.

> ⚠️ Si Terraform también gestiona `worker`, un `terraform apply` podría deshacer el límite de saltos y el perfil IAM, y el agente perdería el acceso a Bedrock. Revisa `terraform plan` antes de aplicar.

Ejemplo para llevarlo a Terraform, adaptando los nombres:

```hcl
resource "aws_vpc_security_group_ingress_rule" "cilium_health" {
  security_group_id            = aws_security_group.nodes.id
  referenced_security_group_id = aws_security_group.nodes.id
  ip_protocol                  = "tcp"
  from_port                    = 4240
  to_port                      = 4240
}

resource "aws_vpc_security_group_ingress_rule" "cilium_icmp" {
  security_group_id            = aws_security_group.nodes.id
  referenced_security_group_id = aws_security_group.nodes.id
  ip_protocol                  = "icmp"
  from_port                    = 8
  to_port                      = -1
}

# Dentro de aws_instance.worker:
#   iam_instance_profile = "ai-agent-node"
#   metadata_options {
#     http_endpoint               = "enabled"
#     http_tokens                 = "required"
#     http_put_response_hop_limit = 3
#   }
```

## 8. Recomendaciones para producción

### Elegir bien el rango de pods

La VPC, los pods y los Services deben usar rangos que no se solapen.

| Rango de pods | Valoración |
|---|---|
| `100.64.0.0/16` | ✅ Buena opción si no se usa en otra red conectada |
| `192.168.0.0/16` | ✅ Válido si no coincide con tu VPN u oficina |
| `172.16.0.0/12` completo | ⚠️ Incluye `172.17.0.0/16`, que Docker usa por defecto |
| `10.0.0.0/8` | ❌ El actual: contiene la VPC entera |

Al instalar Cilium en un clúster nuevo:

```bash
helm install cilium cilium/cilium --namespace kube-system \
  --set ipam.operator.clusterPoolIPv4PodCIDRList='{100.64.0.0/16}' \
  --set ipam.operator.clusterPoolIPv4MaskSize=24
```

> 🚨 No cambies el rango de este clúster en caliente. Los nodos conservan el suyo y hay que recrear los pods. Lo más seguro es planificar una parada o montar un clúster nuevo.

### Dar permisos al pod y no al nodo

Con identidad por pod ya no harían falta ni el rol del nodo ni el límite de 3 saltos.

| Opción | ¿Sirve en este clúster? |
|---|---|
| EKS Pod Identity | ❌ Solo en EKS |
| IRSA | ⚠️ Sí, pero hay que publicar un emisor OIDC y gestionar su webhook |
| IAM Roles Anywhere | ⚠️ Sí, con certificados propios |
| Migrar a EKS | ✅ Permite usar Pod Identity o IRSA de forma sencilla |

## 9. Deshacer los cambios

> ⚠️ Cualquiera de estos pasos deja al agente sin acceso a Bedrock.

```bash
# DNS: vuelve a la configuración original
kubectl replace -f k8s/platform/coredns-original.json
kubectl -n kube-system rollout restart deploy/coredns

# Límite de saltos: primero este paso, después retirar la política
aws ec2 modify-instance-metadata-options --instance-id <instancia-worker> \
  --http-put-response-hop-limit 2 --http-tokens required --http-endpoint enabled
kubectl delete ccnp deny-ec2-metadata
```

Las reglas del security group conviene mantenerlas: sin UDP 8472, la red entre nodos deja de funcionar.

## 10. Lecciones

1. **Empieza por la capa más baja.** Nodos, luego DNS, luego credenciales. Arreglar un problema dejó ver el siguiente.
2. **Prueba desde un pod, no desde el nodo.** Desde el nodo, el DNS parecía correcto.
3. **Lee los contadores de Cilium.** `TTL exceeded` señaló la causa exacta.
4. **Protege antes de abrir.** La política que bloquea IMDS se aplicó antes de subir el límite de saltos.

---

📎 Relacionado: [Cómo accede el agente a Amazon Bedrock](acceso-bedrock.md)
