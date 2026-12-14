# Integração Instagram — Automação Total

Este documento explica como conectar o Instagram no sistema SDR e usar a automação total de mensagens.

---

## 1. Requisitos

- Conta Instagram Business ou Professional (não pessoal).
- Acesso ao [Meta for Developers](https://developers.facebook.com/) (antes Facebook for Developers).
- Servidor SDR rodando em `http://localhost:8088` (ou sua porta).
- Token de acesso de longo prazo do Instagram Graph API.

---

## 2. Configuração no Meta (Facebook/Instagram)

### Passo a passo:

1. **Crie um app no Meta for Developers**
   - Acesse [developers.facebook.com](https://developers.facebook.com/).
   - Clique em "Meus apps" → "Novo app".
   - Dê um nome (ex: "SDR Instagram") e crie.

2. **Configure o Instagram no app**
   - No painel do app, vá em "Produtos" → "Adicionar produto" → "Instagram Basic Display" ou "Instagram Business".
   - Siga o fluxo para conectar um perfil Instagram da sua página Facebook.

3. **Gere um access token de longo prazo**
   - Use o **Graph API Explorer** (selecionando seu app).
   - Gere o token para o endpoint `/access_token`.
   - O token padrão expira em horas; para usar no sistema, converta em **long-lived token**:
     - Acesse: `https://graph.facebook.com/v22.0/oauth/access_token`
     - Parâmetros: `grant_type=extent_token&client_id=SEU_CLIENT_ID&client_secret=SEU_CLIENT_SECRET&access_token=SEU_TOKEN_CURTO`
   - O token resultante dura ~60 dias e pode ser renovado automaticamente.

4. **Defina o verify_token**
   - Escolha uma string aleatória, ex: `sdr-instagram-webhook-2026`.
   - Isso será usado pelo Facebook para validar o webhook.

5. **Configure o webhook**
   - No app Meta, vá em "Configurações" → "Webhooks".
   - Adicione um webhook com URL: `http://SEU_SERVIDOR:8088/api/instagram/webhook`
   - Selecione as assinaturas: `messages`, `message_deliveries`, `message_reads` (no mínimo `messages`).
   - O modo de verificação deve ser `setup` e o `verify_token` o que você definiu acima.
   - Salve e verify o hub — o Facebook fará uma requisição GET com `hub.mode=subscribe&hub.verify_token=SEU_TOKEN&hub.challenge=...`.

---

## 3. Configuração no SDR

### 3.1. Edite o `config.yaml`

Adicione ou atualize o bloco `instagram` no final do `config.yaml`:

```yaml
instagram:
  access_token: "IG_USER_ACCESS_TOKEN_DE_LONGO_PRAZO"   # ← token gerado acima
  ig_user_id: "17841407350123456"                       # ← ID do perfil Instagram (número)
  verify_token: "sdr-instagram-webhook-2026"           # ← deve bater com o do painel Meta
  redirect_uri: "http://localhost:8088/api/instagram/callback"  # URI de retorno do OAuth
```

### 3.2. Reinicie o servidor

Após salvar o `config.yaml`, mate o processo atual e rode novamente:

```bash
pkill -f "python3 web[.]py"
cd /home/fabionunes/teste/sdr && nohup python3 web.py > /tmp/sdr.log 2>&1 &
```

O servidor vai logar um aviso se faltar algo:
```
WARNING Instagram: nenhum access_token configurado. Adicione 'access_token' em config.yaml under 'instagram:' ou defina IG_ACCESS_TOKEN.
```

---

## 4. Conectando o Instagram no painel

1. No sistema, vá na aba **Conexão** (ícone de conexão no menu lateral).
2. Clique no botão **Conectar Instagram**.
3. O sistema abrirá uma nova aba/redirecionamento para o Facebook.
4. Você deverá estar logado na conta Facebook do desenvolvedor e clicar em **Autorizar**.
5. Após autorizar, o Facebook redirecionará de volta para o sistema com o code.
6. O backend trocará o code por `access_token` e salvará no `config.yaml`.
7. O status mudará para **Conectado** e o Instagram ficará disponível para envio de mensagens.

### Botões da tela Conexão Instagram:

- **Conectar Instagram** → abre a tela de autorização do Facebook.
- **Desconectar** → limpa o token e o user ID.
- **Atualizar** → consulta o status atual (online/offline, user ID, número).

---

## 5. Usando o Instagram após conectado

### 5.1. Enviar mensagem automática

Após conectado, qualquer usuário (admin ou atendente) pode enviar mensagem via follow-up:

```bash
# Exemplo: enviar mensagem para o lead ID 4 pelo Instagram
curl -s -X POST http://localhost:8088/api/followup_enviar \
  -H "Content-Type: application/json" \
  -H "X-User-Token: admin" \
  -d '{"lead_id":4,"canal":"instagram","mensagem":"Oi! Tudo bem? Quer agendar uma consulta?"}' | python3 -m json.tool
```

Retorno esperado (sucesso):
```json
{
  "ok": true,
  "canal": "instagram",
  "instagram_resp": {
    "success": true,
    "message_id": "mtm.XXXXXXXXXXXXXXX"
  }
}
```

### 5.2. Recebendo mensagens entrantes

Quando um lead/envia DM para o Instagram conectado, o Facebook envia um POST para:

```
POST /api/instagram/webhook
```

O sistema processa o evento e pode responder automaticamente. O log aparecerá no terminal do servidor:

```
INFO - Mensagem recebida de 17841407350123456: 'Oi, quero saber sobre o curso'
```

Se quiser que o sistema responda automaticamente, adicione na função `process_webhook` do `engine/instagram.py`:

```python
enviar_mensagem(sender_id, "Oi! Recebi sua mensagem. Em breve retornamos.", token)
```

---

## 6. Solução de problemas

| Sintoma | Causa | Correção |
|---------|-------|----------|
| "nenhum access_token configurado" no log | Token não preenchido no `config.yaml` | Preencher `access_token` e reiniciar |
| 403 ao conectar / webhook validação falha | `verify_token` não bate no painel Meta | Igualar `verify_token` em `config.yaml` e no painel Meta |
| Token expira a cada hora | Token é short-lived | Gerar long-lived token via Graph API Explorer |
| Mensagens não chegam ao lead | Instagram Graph API com restrição de envio | Verificar se o user ID está correto e o token tem permissão `instagram_basic`/`pages_messaging` |
| Webhook retorna 403 | Modo do webhook errado no painel Meta | Definir modo `subscribe` e url pública (ngrok para testes locais) |

---

## 7. Próximos passos (opcional)

- Integrar o webhook para responder mensagens entrantes automaticamente (ver `engine/instagram.py` função `process_webhook`).
- Adicionar envio de mídia (foto/video) via `enviar_arquivo()` do `engine/instagram.py` (precisa fazer upload no Media Browse API antes).
- Automatizar renovo do token de acesso (cron job a cada 55 dias).

---
*Documento gerado em dezembro de 2026. O sistema SDR modular já tem o backend pronto; basta configurar o lado Meta conforme acima.*