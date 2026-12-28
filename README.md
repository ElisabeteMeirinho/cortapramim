# Corta Pra Mim

Editor e estúdio de cortes em FastAPI, JavaScript e FFmpeg. O mesmo servidor pode atender o frontend, a API e os retornos de OAuth.

## Rodar localmente

Instale Python 3.11+ e FFmpeg com ffprobe, libx264 e libass. No Windows, ative o ambiente virtual com .venv\Scripts\Activate.ps1 ou use Docker.

```sh
cd backend
python -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --port 8000
```

Abra `http://127.0.0.1:8000/index.html`. Em `backend/.env`, defina `FRONTEND_URL=http://127.0.0.1:8000`, `SESSION_SECRET` com um valor aleatório estável, e as credenciais `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` e `GOOGLE_REDIRECT_URI=http://127.0.0.1:8000/auth/youtube/callback`. Cadastre o mesmo URI no cliente OAuth Web no Google Cloud. Se o app OAuth estiver em teste, cadastre as contas que vão usar o beta.

SQLite e uma pasta de mídia local bastam para o editor funcionar com arquivos em um computador. Para a análise automática de MP4/MOV, legendas sob demanda e capas por IA, configure `OPENAI_API_KEY`. As legendas entram no vídeo quando você as solicita no editor manual ou seleciona a opção de legendas na criação automática.

## YouTube — beta fechada

1. Habilite **YouTube Data API v3** no projeto do cliente OAuth. Conecte o YouTube pelo Dashboard com a conta proprietária do canal.
2. Selecione um vídeo ou live da biblioteca do canal conectado. O editor carrega os metadados oficiais e usa o player incorporado quando disponível. URLs públicas foram descontinuadas; o backend valida a propriedade do conteúdo.
3. Para vídeos do canal conectado, a IA prioriza as legendas retornadas pela API com o escopo `youtube.force-ssl`. Se o botão indicar reconexão, autorize o YouTube novamente.
4. Associe o **MP4/MOV original correspondente ao link** para gerar os arquivos de corte. Quando a análise já tiver sido feita com as legendas oficiais, o programa pode reaproveitar os intervalos. Use o arquivo original local ou obtenha um vídeo próprio pelo YouTube Studio ou pelo Google Takeout, de acordo com o que o Google disponibilizar na sua conta.

A Data API fornece metadados e, conforme as permissões, legendas. Os binários dos vídeos para edição vêm do upload do original.

## Atualizar o serviço existente para v10.25.0

No serviço `cortapramim.onrender.com`, confirme em **Settings** o repositório, o runtime **Docker**, o plano **Free** e o health check `/api/health`. Registre o SHA atualmente em produção e deixe **Auto-Deploy → Off** antes de publicar a revisão no GitHub. Faça backup dos dados disponíveis no disco local antes da troca.

Preserve as credenciais existentes e use **Environment → Save only** para preparar novas variáveis. Após a aprovação e a publicação do commit, use **Deploys → Manual Deploy → Deploy a specific commit** no serviço atual. Quando o deploy estiver **Live**, confirme `"version":"10.25.0"` em `/api/health` e **v10.25.0** no editor. Teste **Criar cortes** na biblioteca, a troca entre modo manual e IA, e uma live do canal. [Deploy manual](https://render.com/docs/deploys#manual-deploys) · [Variáveis do Render](https://render.com/docs/configure-environment-variables)

## Persistência com o Render Free

O Web Service continua usando o plano `free` e um processo Uvicorn, com um trabalho pesado de cada vez.

1. No Neon, crie um projeto Free na região disponível mais próxima do Render. Abra **Connect**, selecione o banco e desative **Connection pooling** para copiar a string direta com TLS.
2. No Cloudflare, abra **R2 → Create bucket** e crie um bucket privado. Em **Manage R2 API Tokens**, crie um token **Object Read & Write** limitado a esse bucket e copie o endpoint, Access Key ID e Secret Access Key.
3. No serviço atual do Render, abra **Environment** e adicione as variáveis abaixo quando for ativar a mudança. Preserve o valor de `SESSION_SECRET` e as credenciais OAuth existentes.

| Variável | Valor |
| --- | --- |
| `DATABASE_URL` | String PostgreSQL de um banco externo, por exemplo um projeto Neon Free. Use a conexão **direta** com TLS, incluindo `sslmode=require`. Um pooler em *modo sessão* também é compatível. O worker usa um lock PostgreSQL de sessão. |
| `MEDIA_S3_BUCKET` | Nome de um bucket **privado** de armazenamento compatível com S3. Configure para preservar originais, cortes e capas após reinicializações. |
| `MEDIA_S3_ENDPOINT` | URL S3 do provedor, sem o nome do bucket. No Cloudflare R2 use `https://<ACCOUNT_ID>.r2.cloudflarestorage.com`. Para AWS S3, deixe a variável ausente. |
| `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` | Credenciais do bucket com leitura, escrita e remoção de objetos. Restrinja as credenciais ao bucket do app. |
| `AWS_DEFAULT_REGION` | Região do bucket. Para R2 use `auto`. |
| `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` | Credenciais Google atuais. Se usar `GOOGLE_REDIRECT_URI`, mantenha o endereço cadastrado no Google Cloud. |
| `OPENAI_API_KEY` | Necessária para transcrever arquivos, gerar legendas sincronizadas e criar capas por IA. Confira o saldo e a disponibilidade de modelos no projeto da chave. |
| `GEMINI_API_KEY` | Opcional. Alternativa na seleção editorial a partir de uma transcrição ou legenda disponível. |

A aplicação cria as tabelas na inicialização. O Render Free pode suspender o serviço quando está ocioso. A interface consulta o progresso enquanto está aberta e, com banco e mídia externos, o worker recupera tarefas interrompidas quando o serviço voltar. Em **Cloudflare R2 → bucket privado → Settings → Object lifecycle rules**, configure uma regra para o prefixo `cortapramim/`. Um ponto de partida para o beta é expirar objetos após 30 dias e cancelar uploads multipart incompletos após um dia. Com a expiração, o histórico pode continuar no banco e o arquivo deixar de estar disponível para download. A franquia e a elegibilidade do armazenamento e do banco dependem da conta e do uso. Transcrição e geração de imagens podem consumir créditos.

Por padrão o cache local com bucket ativo limpa arquivos sem acesso por seis horas. Sem bucket, os arquivos locais expiram após sete dias sem acesso e podem desaparecer antes disso quando o Render reiniciar. O banco mantém os cortes e o histórico de aprovação. Resultados transitórios da fila são removidos depois de 14 dias e análises reaproveitáveis depois de sete dias.

### Beta fechada

Mantenha `BETA_ALLOWED_EMAILS` com os e-mails Google autorizados e `MASTER_EMAILS` com os administradores atuais. Comece com 3 cortes por análise (máximo 5 por solicitação; `CPM_MAX_AUTO_CUTS`), capa por frame como padrão e publicação somente após aprovação. Cobrança comercial fica fora desta fase; a franquia existente permanece como proteção de consumo. A análise editorial continua textual, inclusive para gameplay; análise visual é uma evolução pendente. Importar o arquivo original ainda exige upload; não há captura automática do binário nem gravação de live em andamento.

### Variáveis opcionais

- `FFMPEG_THREADS=1` limita o paralelismo de cada processo. A saída padrão tem 720p na menor dimensão, nas proporções 9:16, 16:9, 1:1 e 4:5. Para saída maior, use `CPM_OUTPUT_1080P=true`.
- `MAX_SOURCE_UPLOAD_MB=700`, `CPM_MAX_AI_MINUTES=240`, `MEDIA_LOCAL_TTL_SECONDS=604800`, `MEDIA_CACHE_TTL_SECONDS=21600`.
- `OPENAI_TEXT_MODEL=gpt-4.1-mini`, `GEMINI_MODEL=gemini-3.1-flash-lite`, `OPENAI_IMAGE_MODEL=gpt-image-1`. `AI_PROVIDER=gemini` prefere Gemini para a seleção editorial. A transcrição cronometrada usa `whisper-1`.
- `CPM_DB_PATH` e `CPM_MEDIA_DIR` permitem definir caminhos locais. `BETA_ALLOWED_EMAILS` continua disponível.

### Migrar um SQLite antigo

Se tiver acesso ao SQLite antigo, faça um backup consistente com a função `.backup` do SQLite e guarde o arquivo fora do repositório. Antes de abrir o novo ambiente para uso, aponte `DATABASE_URL` para o PostgreSQL de destino. Teste primeiro em um banco isolado.

```sh
cd backend
python -m app.migrate_sqlite /caminho/cpm-backup.sqlite3
```

O comando informa as linhas copiadas e as já existentes. A migração cobre as tabelas do banco, incluindo contas e assinaturas. O histórico antigo que existia apenas em memória não consta desse backup. Se houver uma cópia recuperável dos arquivos de mídia, preserve-a separadamente. Para novas renderizações, envie os originais novamente.

## Testes

```sh
cd backend
pip install -r requirements-test.txt
python -m unittest discover -s tests -v
```

O teste usa vídeos sintéticos e o FFmpeg local. As APIs externas são simuladas. Para testar PostgreSQL, defina `CPM_TEST_DATABASE_URL` apontando para um banco de testes. A suíte cria e remove um esquema próprio para isolar os dados.


## Referências

- [YouTube Data API](https://developers.google.com/youtube/data/reference/rest) e [download de vídeos próprios](https://support.google.com/youtube/answer/56100)
- [Plano Neon Free](https://neon.com/pricing) e [franquia do Cloudflare R2](https://developers.cloudflare.com/r2/pricing/)
- [Modelos da OpenAI](https://developers.openai.com/api/docs/models) e [modelos do Gemini](https://ai.google.dev/gemini-api/docs/models)

## v10.26.0 — beta gameplay

- Até 12 janelas de gameplay distribuídas pela duração, escolhidas por pistas de reação e palavras-chave na transcrição. Cada janela usa até duas imagens; o limite é 24 imagens, não uma análise de todos os frames. Os intervalos não se sobrepõem.
- Shorts de gameplay preservam o quadro inteiro por padrão. A IA pode ampliar uma webcam fixa quando a identifica em ambas as imagens e fornece coordenadas válidas, sem ocultar a cena do jogo. Sem webcam confiável, mantém o quadro inteiro. O editor permite escolher quadro inteiro ou recorte central.
- O layout preservado evita ampliar o vídeo horizontal antes do recorte, usa CRF 25 e mantém 720×1280, 30 fps e áudio. Transcrições são reaproveitadas no cache da mesma fonte e conta para novas seleções (quando já disponíveis).
- Privado é o padrão de publicação. Agendamento no YouTube exige confirmação explícita de Público; Instagram também exige Público, pois não há opção privada por vídeo. Nenhuma publicação automática foi habilitada.
- Arquivos WebM são aceitos na seleção de origem. O limite atual de 700 MB e o padrão de 240 minutos continuam. Teste lives longas em ambiente isolado; a precisão de jogadas sem fala continua limitada pela amostragem.
