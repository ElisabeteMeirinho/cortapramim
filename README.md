# Corta Pra Mim v9 — Beta Online

Versão preparada para testes externos por link HTTPS no Render.

## O que mudou
- frontend e FastAPI podem rodar no mesmo domínio;
- URLs da API deixam de ficar presas ao localhost quando publicado;
- Docker inclui Python, FFmpeg e Node 22;
- `render.yaml` pronto para criar um Web Service;
- OAuth usa automaticamente a URL pública do Render quando `GOOGLE_REDIRECT_URI` não é definida;
- cookies de sessão são HTTPS em produção;
- `BETA_ALLOWED_EMAILS` permite limitar o beta a contas Google específicas;
- segredos, vídeos, `.env` e `.venv` continuam fora do repositório/ZIP.

## Teste local
Backend:
```powershell
cd backend
.\.venv\Scripts\Activate.ps1
py -m uvicorn app.main:app --port 8000
```

Frontend (outro terminal, raiz do projeto):
```powershell
py -m http.server 5500 --directory frontend
```

Abra `http://127.0.0.1:5500/index.html`.

## Publicar o beta no Render
1. Envie este projeto para um repositório privado no GitHub.
2. No Render, crie um Web Service a partir do repositório ou use o `render.yaml`.
3. Configure `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` e, opcionalmente, `BETA_ALLOWED_EMAILS`.
4. Depois do primeiro deploy, copie a URL `https://...onrender.com`.
5. No Google Cloud Console, adicione como URI de redirecionamento autorizada:
   `https://SEU-SERVICO.onrender.com/auth/youtube/callback`
6. Enquanto o OAuth estiver em modo de teste, adicione também as contas dos testadores no Google Cloud.

## Limitação importante do plano gratuito
O filesystem do Render Free é temporário. Vídeos baixados, cortes e o histórico em memória podem desaparecer quando o serviço reiniciar ou dormir. Esta versão é adequada para beta funcional, não para produção definitiva. O próximo passo de infraestrutura é banco + armazenamento de objetos.
