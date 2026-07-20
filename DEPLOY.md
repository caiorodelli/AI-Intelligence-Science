# BotPontual — Setup completo

> Projeto em `C:\botpontual\`  
> Stack: Python 3.12 · AWS Lambda · DynamoDB · EventBridge · Telegram

---

## 1. Pré-requisitos

- AWS CLI configurado (`aws configure`)
- Python 3.12 no PATH
- Token do bot Telegram já criado no @BotFather
- Chave Gemini do Google AI Studio

---

## 2. Criar a tabela DynamoDB

```powershell
aws dynamodb create-table `
  --table-name Pontual_Tarefas_Dev `
  --attribute-definitions `
      AttributeName=data,AttributeType=S `
      AttributeName=timestamp,AttributeType=S `
  --key-schema `
      AttributeName=data,KeyType=HASH `
      AttributeName=timestamp,KeyType=RANGE `
  --billing-mode PAY_PER_REQUEST `
  --region us-east-1
```

Aguarde o status ficar `ACTIVE` antes de continuar:

```powershell
aws dynamodb describe-table --table-name Pontual_Tarefas_Dev --region us-east-1 --query "Table.TableStatus"
```

---

## 3. Criar a função Lambda

Use a mesma role do projeto dieta-telegram.  
Substitua `<ARN_DA_SUA_ROLE>` pelo ARN real.

```powershell
aws lambda create-function `
  --function-name botpontual `
  --runtime python3.12 `
  --role <ARN_DA_SUA_ROLE> `
  --handler main.lambda_handler `
  --timeout 30 `
  --memory-size 256 `
  --region us-east-1 `
  --zip-file fileb://function.zip
```

> Se preferir criar pelo console: Runtime Python 3.12, handler `main.lambda_handler`, role existente.

---

## 4. Variáveis de ambiente

```powershell
aws lambda update-function-configuration `
  --function-name botpontual `
  --environment "Variables={
    TELEGRAM_BOT_TOKEN=SEU_TOKEN_AQUI,
    TELEGRAM_CHAT_ID=SEU_CHAT_ID_AQUI,
    GEMINI_API_KEY=SUA_CHAVE_AQUI,
    DYNAMODB_TABLE_NAME=Pontual_Tarefas_Dev
  }" `
  --region us-east-1
```

---

## 5. Build e deploy do código

```powershell
# Instalar dependências
pip install requests pytz -t package/

# Copiar main.py para dentro do package
copy main.py package\

# Zipar
Compress-Archive -Path package/* -DestinationPath function.zip -Force

# Deploy
aws lambda update-function-code `
  --function-name botpontual `
  --zip-file fileb://function.zip `
  --region us-east-1
```

---

## 6. Function URL (fazer pelo Console AWS)

1. Abra a função **botpontual** no Console Lambda
2. Aba **Configuration** → **Function URL** → **Create function URL**
3. Auth type: **NONE**
4. Salve a URL gerada (ex: `https://xxxxxxxxxxxx.lambda-url.us-east-1.on.aws/`)

Depois, adicione a permissão pública via CLI:

```powershell
aws lambda add-permission `
  --function-name botpontual `
  --statement-id allow-public-access `
  --action lambda:InvokeFunctionUrl `
  --principal "*" `
  --function-url-auth-type NONE `
  --region us-east-1
```

---

## 7. Registrar o webhook do Telegram

Substitua `URL_DA_FUNCTION` pela URL gerada no passo 6.

```powershell
Invoke-RestMethod -Uri "https://api.telegram.org/botSEU_TOKEN_AQUI/setWebhook?url=URL_DA_FUNCTION"
```

Verificar:

```powershell
Invoke-RestMethod -Uri "https://api.telegram.org/botSEU_TOKEN_AQUI/getWebhookInfo"
```

---

## 8. EventBridge — dois lembretes automáticos

### 8a. Lembrete de URGÊNCIAS (a cada 30 minutos, 07h–22h)

Crie um arquivo `targets-urgencia.json`:

```powershell
[System.IO.File]::WriteAllText(
  "$PWD\targets-urgencia.json",
  '[{"Id":"botpontual-urgencia","Arn":"arn:aws:lambda:us-east-1:SEU_ACCOUNT_ID:function:botpontual"}]'
)
```

Criar a regra (cron: 07h–22h a cada 30 min, horário UTC = 10h–01h):

```powershell
aws events put-rule `
  --name "botpontual-urgencia-30min" `
  --schedule-expression "cron(0,30 10-23,0-1 * * ? *)" `
  --state ENABLED `
  --region us-east-1
```

Adicionar o target:

```powershell
aws events put-targets `
  --rule "botpontual-urgencia-30min" `
  --targets file://targets-urgencia.json `
  --region us-east-1
```

Permissão para o EventBridge invocar o Lambda:

```powershell
aws lambda add-permission `
  --function-name botpontual `
  --statement-id eventbridge-urgencia `
  --action lambda:InvokeFunction `
  --principal events.amazonaws.com `
  --source-arn arn:aws:events:us-east-1:SEU_ACCOUNT_ID:rule/botpontual-urgencia-30min `
  --region us-east-1
```

**Importante:** O lembrete de urgências só dispara quando há urgências pendentes.
A função ignora silenciosamente se a lista estiver vazia.

---

### 8b. Lembrete de TAREFAS NORMAIS (10h e 14h, horário de Brasília)

Arquivo de targets:

```powershell
[System.IO.File]::WriteAllText(
  "$PWD\targets-tarefas.json",
  '[{"Id":"botpontual-tarefas","Arn":"arn:aws:lambda:us-east-1:SEU_ACCOUNT_ID:function:botpontual"}]'
)
```

Regra (10h e 14h BRT = 13h e 17h UTC):

```powershell
aws events put-rule `
  --name "botpontual-tarefas-diarias" `
  --schedule-expression "cron(0 13,17 * * ? *)" `
  --state ENABLED `
  --region us-east-1
```

Target:

```powershell
aws events put-targets `
  --rule "botpontual-tarefas-diarias" `
  --targets file://targets-tarefas.json `
  --region us-east-1
```

Permissão:

```powershell
aws lambda add-permission `
  --function-name botpontual `
  --statement-id eventbridge-tarefas `
  --action lambda:InvokeFunction `
  --principal events.amazonaws.com `
  --source-arn arn:aws:events:us-east-1:SEU_ACCOUNT_ID:rule/botpontual-tarefas-diarias `
  --region us-east-1
```

---

### Como o Lambda distingue qual regra disparou?

O EventBridge envia `detail-type` no evento. O código usa esse campo:

| Regra                      | `detail-type` esperado contém |
|----------------------------|-------------------------------|
| `botpontual-urgencia-30min`| `"urgencia"` ou `"urgência"`  |
| `botpontual-tarefas-diarias`| `"tarefa"` ou `"lembrete"`   |

**Configure o `detail-type` no target de cada regra.**  
Crie os arquivos de target com o campo `Input` para sobrescrever o `detail-type`:

```powershell
# Target urgência com detail-type customizado
[System.IO.File]::WriteAllText(
  "$PWD\targets-urgencia.json",
  '[{"Id":"botpontual-urgencia","Arn":"arn:aws:lambda:us-east-1:SEU_ACCOUNT_ID:function:botpontual","Input":"{\"source\":\"aws.events\",\"detail-type\":\"lembrete_urgencia\"}"}]'
)

# Target tarefas com detail-type customizado
[System.IO.File]::WriteAllText(
  "$PWD\targets-tarefas.json",
  '[{"Id":"botpontual-tarefas","Arn":"arn:aws:lambda:us-east-1:SEU_ACCOUNT_ID:function:botpontual","Input":"{\"source\":\"aws.events\",\"detail-type\":\"lembrete_tarefa\"}"}]'
)
```

Depois rode os `put-targets` normalmente com `file://targets-urgencia.json` e `file://targets-tarefas.json`.

---

## 9. Teste manual via CLI

```powershell
# Testar lembrete de urgências
[System.IO.File]::WriteAllText(
  "$PWD\payload.json",
  '{"source":"aws.events","detail-type":"lembrete_urgencia"}'
)
aws lambda invoke --function-name botpontual --payload file://payload.json out.json --region us-east-1
cat out.json

# Testar lembrete de tarefas
[System.IO.File]::WriteAllText(
  "$PWD\payload.json",
  '{"source":"aws.events","detail-type":"lembrete_tarefa"}'
)
aws lambda invoke --function-name botpontual --payload file://payload.json out.json --region us-east-1
cat out.json
```

---

## 10. Exemplos de uso no Telegram

| O que você manda                          | O que o bot faz                          |
|-------------------------------------------|------------------------------------------|
| `lembra de pagar o boleto`                | Salva tarefa normal                      |
| `URGENTE: reunião com cliente em 20 min`  | Salva urgência (lembrete a cada 30 min)  |
| `anotei, pode tirar o boleto`             | Conclui a tarefa do boleto               |
| `resolvi a urgência da reunião`           | Conclui a urgência                       |
| `minhas tarefas`                          | Lista só tarefas normais                 |
| `minhas urgências`                        | Lista só urgências                       |
| `o que tenho pendente?`                   | Lista tudo (urgências + tarefas)         |

---

## 11. Parte 2 — Multi-bot com DynamoDB compartilhado

> **Sim, é totalmente possível e é exatamente o padrão certo.**

A ideia:
- Um DynamoDB separado com dados da empresa (ex: `Empresa_Dados`)
- Múltiplas Lambdas (bots diferentes) com a **mesma role IAM** que tem permissão nessa tabela
- Cada bot acessa via `boto3` normalmente, só muda o `DYNAMODB_TABLE_NAME`
- Isolamento por namespace de chaves: `cliente#ID`, `projeto#ID`, `contato#ID` etc.

Na Parte 2 podemos criar a tabela compartilhada, definir o schema de namespace e
conectar quantos bots quisermos nela.

---

## Schema do DynamoDB — resumo

| PK (data)               | SK (timestamp)     | Campos extras                    |
|-------------------------|--------------------|----------------------------------|
| `tarefa#2025-07-17`     | ISO datetime       | descricao, status, lista         |
| `urgencia#2025-07-17`   | ISO datetime       | descricao, status, lista         |

Futuro (Parte 2):

| PK (data)               | SK (timestamp)     | Campos extras                    |
|-------------------------|--------------------|----------------------------------|
| `cliente#ID`            | ISO datetime       | nome, contato, dados...          |
| `projeto#ID`            | ISO datetime       | descricao, status, responsavel...|
