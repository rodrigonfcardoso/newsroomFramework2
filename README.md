# newsroomFramework

## Como setar o ambiente

### Dê um clone do projeto e instale as dependências
* > git clone https://github.com/edisonik/newsroomFramework.git
* > cd newsroomFramework
* > sudo apt-get update
* > xargs -a dependencies.txt sudo apt-get install

### Instale o pip
  > sudo apt-get install python3-pip

### Configure o ambiente virtual
  > python3 -m venv .venv

### Ative o ambiente virtual
  > source .venv/bin/activate
  
No Windows PowerShell, ative-o com:
  > .\.venv\Scripts\Activate.ps1

### Instale os requerimentos utilizando o pip
  > python -m pip install -r python_requirements.txt

### Crie o banco SQLite e carregue as ontologias
  > python manage.py migrate

O comando cria/atualiza `db.sqlite3` e carrega as ontologias locais nas tabelas
do CMS. Para executar a aplicação localmente, nenhuma configuração adicional é
necessária.

### Configuração de produção
Defina `DJANGO_DEBUG=false`, `DJANGO_SECRET_KEY` com uma chave nova e secreta,
e `DJANGO_ALLOWED_HOSTS` com os domínios permitidos. Configure HTTPS no
servidor/proxy. Só depois de confirmar HTTPS, habilite
`DJANGO_SECURE_SSL_REDIRECT=true` e defina `DJANGO_SECURE_HSTS_SECONDS`.


## Como executar o ambiente

### Execute o servidor
  > python manage.py runserver
### Acesse o sistema pela seguinte url
  > http://127.0.0.1:8000/menu/
  
### Para acessar o sistema administrador do Django:
  * > Crie um usuário com o comando: python manage.py createsuperuser
  * > python manage.py runserver
  * > Acesse http://127.0.0.1:8000/admin/

## Para mais informações acesse a Wiki
