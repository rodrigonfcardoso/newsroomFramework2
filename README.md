# newsroomFramework

## Como baixar e executar

### Baixe o projeto
```bash
git clone https://github.com/rodrigonfcardoso/newsroomFramework2.git
cd newsroomFramework2
```

É necessário ter Git e Python instalados. Crie um ambiente virtual na pasta do
projeto:

No Windows PowerShell:
```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
```

No Linux ou macOS:
```bash
python3 -m venv .venv
source .venv/bin/activate
```

Com o ambiente virtual ativado, instale as dependências:
```bash
python -m pip install -r python_requirements.txt
```

### Crie o banco SQLite e carregue as ontologias
```bash
python manage.py migrate
```

O comando cria/atualiza `db.sqlite3` e carrega as ontologias locais nas tabelas
do CMS. Para executar a aplicação localmente, nenhuma configuração adicional é
necessária.

### Configure o assistente de IA
O assistente requer uma chave da API Gemini. Defina `GEMINI_API_KEY` no
ambiente ou em um arquivo `.env` na raiz do projeto. O `.env` é ignorado pelo
Git; nunca adicione a chave diretamente ao código ou a um commit.

O modelo padrão é `gemini-3.5-flash-lite`; o assistente tenta também
`gemini-3.1-flash-lite` e `gemini-3.8-flash` quando um modelo está ocupado ou
indisponível. Configure `GEMINI_MODEL` para escolher o modelo principal.
Configure `GEMINI_FALLBACK_MODELS` com uma lista separada por vírgulas para
substituir os fallbacks, ou `GEMINI_FALLBACK_MODEL` para configurar apenas um.
Se nenhum modelo responder, o assistente informa que está indisponível e
permite continuar a edição manualmente.
As sugestões que correspondem a conceitos da ontologia aparecem pré-selecionadas
para revisão; ao anotar ou salvar, somente as opções selecionadas são associadas
ao artigo. Quando uma sugestão da IA corresponde a um conceito da ontologia,
seus conceitos-pai também são incluídos, seguindo a expansão hierárquica do
String Matching. O botão "Anotar conceitos" combina essas opções com os
conceitos encontrados automaticamente no texto. Ao salvar o formulário após
uma análise, o CMS registra cada sugestão da IA, os trechos citados, o URI
associado quando há correspondência e se o conceito foi mantido ou rejeitado.
Sugestões sem URI também são registradas. Esses registros ficam disponíveis
no Django Admin, em "AI concept evidences".

### Configuração de produção
Defina `DJANGO_DEBUG=false`, `DJANGO_SECRET_KEY` com uma chave nova e secreta,
e `DJANGO_ALLOWED_HOSTS` com os domínios permitidos. Configure HTTPS no
servidor/proxy. Só depois de confirmar HTTPS, habilite
`DJANGO_SECURE_SSL_REDIRECT=true` e defina `DJANGO_SECURE_HSTS_SECONDS`.


## Acesso ao sistema

Inicie o servidor local:
```bash
python manage.py runserver
```

Acesse http://127.0.0.1:8000/menu/.

### Para acessar o sistema administrador do Django:
Crie um usuário administrador:
```bash
python manage.py createsuperuser
```

Depois, inicie o servidor e acesse http://127.0.0.1:8000/admin/.

## Para mais informações acesse a Wiki
