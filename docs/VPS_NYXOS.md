# VPS NyxOS

## Objetivo

O primeiro atalho do Infinity passa a controlar o backend de VPS local do NyxOS.

A implementação usa **libvirt/KVM** como hypervisor e o comando `virsh` para gerenciamento. O libvirt permite listar, iniciar, desligar, reiniciar, destruir e configurar autostart de domínios; a camada NyxOS chama essas operações sem aceitar shell arbitrário.

## Componentes

- `nixal_vps.py` — camada de controle do hypervisor.
- `nyxal_web_api.py` — endpoints locais:
  - `GET /api/vps/status`
  - `GET /api/vps/instances`
  - `GET /api/vps/contexto`
  - `POST /api/vps/action`
  - `POST /api/vps/provisionar`
- `interface/index.html` — primeiro atalho Infinity funcional.
- `deploy/vps/instalar_nyxos_vps.sh` — instala KVM/libvirt/virt-install/qemu-img em Debian/Ubuntu.
- `deploy/vps/preparar_base_ubuntu.sh` — baixa uma imagem oficial Ubuntu Server 24.04 para servir de base.
- `teste_nixal_vps.py` — validações determinísticas da camada.

As imagens Ubuntu Cloud são publicadas oficialmente pela Canonical e incluem imagens para execução em KVM.

## Preparação no host

Depois de instalar o NyxOS:

```bash
cd ~/Nyxal
bash deploy/vps/instalar_nyxos_vps.sh
```

Faça logout/login para os grupos `libvirt` e `kvm` entrarem na sessão.

Depois:

```bash
bash deploy/vps/preparar_base_ubuntu.sh
virsh -c qemu:///system list --all
```

A imagem base fica, por padrão, em:

```text
~/NyxOS/VPS/ubuntu-24.04-server-cloudimg-amd64.img
```

## Provisionamento

No Infinity → **VPS**, informe:

- nome da VPS;
- caminho da imagem base;
- RAM (512–32.768 MB);
- vCPU (1–16);
- disco (8–256 GB);
- chave pública SSH.

Atenção de segurança: o endpoint de provisionamento exige Bearer mesmo em loopback. Configure NYXAL_API_TOKEN e envie o token por um cliente autenticado no backend ou por um proxy autenticado. A interface web local não recebe nem armazena o segredo; por isso, sem uma sessão/proxy autenticado, a ação de provisionar pela tela será recusada (401/403). Não injete o token em JavaScript, HTML, URL ou armazenamento do navegador.

Na rota `POST /api/vps/action`, iniciar, desligar e reiniciar continuam disponíveis ao painel local por loopback. Destruir uma VM e alterar a política persistente de autostart (habilitar ou desabilitar) são ações protegidas: ficam bloqueadas por padrão e exigem a habilitação explícita de `NYXAL_VPS_ACACOES_IRREVERSIVEIS=true` **e** um Bearer válido. A variável de habilitação não substitui autenticação. A opção `autostart` enviada durante `POST /api/vps/provisionar` continua coberta pelo Bearer obrigatório dessa própria rota.

A imagem precisa estar dentro do diretório de storage dedicado; imagens fora dele e caminhos por link simbólico são recusados. O provisionamento considera a memória disponível e as quotas de CPU do cgroup do processo (v1/v2), incluindo os ancestrais visíveis, além dos tetos de 32 GB/16 vCPUs. Sem quota cgroup de memória, usa MemAvailable do host e reserva 20% para o sistema. Uma hierarquia cgroup v2 que não possa ser mapeada para um diretório existente, ou limites que não possam ser lidos com segurança, bloqueiam o provisionamento. Tipos booleanos, floats e strings numéricas são recusados.

O NyxOS cria um disco QCOW2 independente e registra a máquina no libvirt.

## Limite atual

Esta primeira versão é o **control plane local**. Ela ainda não é um produto de hospedagem público: IP público, NAT/bridge dedicado, DNS, cobrança, isolamento comercial, snapshots, backup, migração e painel de cliente ficam para as próximas etapas.

A arquitetura foi deixada preparada para evoluir para isso sem transformar o NyxOS em um executor de shell arbitrário.
