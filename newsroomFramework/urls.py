"""newsroomFramework URL Configuration

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/4.2/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.contrib import admin
from django.urls import path, re_path
from django.views.generic import RedirectView

from cms.views import *
from kms.views import *

urlpatterns = [
    path('admin/', admin.site.urls),
    path('', RedirectView.as_view(pattern_name='menu', permanent=False), name='home'),
    path('kms/', kms),
    path('add/', ArticleCreateView.as_view(), name='article-add'),
    path('<int:pk>/edit/', ArticleUpdateView.as_view(), name='article-edit'),
    path('<int:pk>/delete/', ArticleDeleteView.as_view(), name='article-delete'),
    path('<int:pk>/publish/', PublishedArticle, name='article-publish'),
    path('<int:pk>/publish/rdf', PublishedRdf, name='article-rdf'),
    re_path(r'^search/', ArticleSearchView.as_view(), name='article-search'),
    re_path(r'^list/', ArticleListView.as_view(), name='article-list'),
    re_path(r'^menu/', Menu, name='menu'),
    # Rota chamada pelo formulário para solicitar sugestões ao assistente de IA.
    path('ai-assistant/', ai_assistant_view, name='ai-assistant'),
    path('string-matching/', string_matching_view, name='string-matching'),
]
