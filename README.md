# Corta Pra Mim — v3 (prévia real)

Nesta versão, a conexão com YouTube traz a biblioteca do canal e o motor local gera arquivos MP4 verticais reais para aprovação.

## O que mudou
- Upload do arquivo original correspondente ao vídeo selecionado.
- Análise local v1 por atividade de áudio para localizar candidatos.
- Renderização real 9:16 com FFmpeg.
- Fila com status Analisando / Renderizando / Aguardando aprovação.
- Botão **Assistir** abre a prévia vertical antes de aprovar.
- Aprovar e descartar só depois da prévia.

## Dependências
- Python 3.13+
- FFmpeg + ffprobe disponíveis no PATH
- Credenciais Google OAuth no `backend/.env`

## Backend
```powershell
cd backend
py -m venv .venv
.\.venv\Scripts\Activate.ps1
py -m pip install -r requirements.txt
py -m uvicorn app.main:app --port 8000
```

## Frontend
Em outro terminal:
```powershell
cd frontend
py -m http.server 5500
```
Abra `http://127.0.0.1:5500`.

## Importante
A YouTube Data API é usada para autenticação e biblioteca. O arquivo audiovisual não é baixado automaticamente do YouTube nesta versão; o criador envia o arquivo original para o motor de corte. Isso também evita depender de métodos não oficiais de download.

A seleção atual é uma análise local v1 baseada em atividade de áudio. Transcrição, palavras-chave semânticas, análise visual, legendas e thumbnail por IA são as próximas camadas do motor.
