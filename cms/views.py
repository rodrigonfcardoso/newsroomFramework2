from html import escape, unescape
import re

from django.shortcuts import get_object_or_404, render
from django.http import HttpResponse, HttpResponseRedirect
from django.template.loader import render_to_string
from django.views.generic.edit import CreateView, UpdateView, DeleteView
from django.urls import reverse
from django.views.generic.list import ListView
from django.db import transaction
from cms.forms import ArticleForm
from cms.make_set import SearchSyntaxError, make_set
from cms.models import Artigo, Recurso, Tripla, Publicado, Editoria, Creator
from cms.annotator import Annotator
from cms.annotator import load_ontology


_LEGACY_RESOURCE_HREF = re.compile(r"href=&lt;[^*&]+ \*([^*]+)\*&gt;")
_ANCHOR_HREF = re.compile(r'(<a\b[^>]*\bhref=["\'])(.*?)(["\'][^>]*>)', re.IGNORECASE)


def _repair_legacy_resource_links(html):
    return _LEGACY_RESOURCE_HREF.sub(
        lambda match: f'href="{escape(match.group(1), quote=True)}"',
        html,
    )


def _normalize_resource_uri(uri):
    parts = uri.split("*", 2)
    if len(parts) == 3:
        return parts[1].strip()
    return uri.strip().strip("<>")


def _link_concepts_to_publication_rdf(html, concept_uris, rdf_url):
    concept_uris = {_normalize_resource_uri(uri) for uri in concept_uris}
    html = _repair_legacy_resource_links(html)
    escaped_rdf_url = escape(rdf_url, quote=True)

    def replace_href(match):
        href = match.group(2)
        if _normalize_resource_uri(unescape(href)) in concept_uris:
            return f"{match.group(1)}{escaped_rdf_url}{match.group(3)}"
        return match.group(0)

    return _ANCHOR_HREF.sub(replace_href, html)


class ArticleCreateView(CreateView):
    model = Artigo
    form_class = ArticleForm
    template_name = 'cms/article_form.html'

    @transaction.atomic
    def form_valid(self, form):
        self.object = form.save(commit=False)

        if self.request.POST.get("annotate"):
            self.object.annotate()
            form.save_m2m()
        else:
            self.object.save()
            form.save_m2m()
        return HttpResponseRedirect(self.object.get_absolute_url())

    def dispatch(self, request, *args, **kwargs):
        return super(ArticleCreateView, self).dispatch(request, *args, **kwargs)

class ArticleUpdateView(UpdateView):
    model = Artigo
    form_class = ArticleForm
    template_name = 'cms/article_form.html'

    def get_related_articles(self):
        article = self.object
        article_concepts = set(
            Tripla.objects.filter(artigo=article)
            .values_list("objeto__uri", flat=True)
        )
        if not article_concepts:
            return []

        articles = list(
            Artigo.objects.filter(
                pk__in=Publicado.objects.values_list("artigo_id", flat=True)
            )
            .exclude(pk=article.pk)
            .distinct()
        )
        if not articles:
            return []

        article_ids = [candidate.pk for candidate in articles]
        concepts_by_article = {article_id: set() for article_id in article_ids}
        for article_id, uri in Tripla.objects.filter(
            artigo_id__in=article_ids
        ).values_list("artigo_id", "objeto__uri"):
            concepts_by_article[article_id].add(uri)

        ontology = load_ontology()
        ontology_nodes = {str(entity): entity for entity in ontology.all_classes}
        ranked_articles = [
            (
                Annotator.get_number_of_brothers(
                    article_concepts,
                    concepts_by_article[candidate.pk],
                    ontology_nodes,
                ),
                candidate,
            )
            for candidate in articles
        ]
        ranked_articles.sort(key=lambda item: (-item[0], item[1].pk))
        return [candidate for _, candidate in ranked_articles]

    def get_context_data(self, **kwargs):

        article = self.object
        return dict(
            super().get_context_data(**kwargs),
            related_articles=self.get_related_articles()[:5],
            related_concepts=Recurso.objects.filter(
                pk__in=Tripla.objects.filter(artigo=article).values("objeto_id")
            ).distinct(),
            editor=article.editoria.all(),
            autors=article.creators.all(),
        )

    @transaction.atomic
    def form_valid(self, form):
        self.object = form.save(commit=False)

        if self.request.POST.get("annotate"):
            self.object.annotate()
            form.save_m2m()
        elif self.request.POST.get("add_concept"):
            self.object.save(concepts=(self.request.POST.getlist('concepts') + [form.cleaned_data['concept_to_add'].pk]))
            form.save_m2m()
        elif self.request.POST.get("publish"):
            self.object.save(concepts=self.request.POST.getlist("concepts"))
            form.save_m2m()
            html = render_to_string(
                template_name="cms/published.html",
                context=self.get_context_data(),
            )
            self.object.publish(html=html)
        else:
            self.object.save(concepts=(self.request.POST.getlist('concepts')))
            form.save_m2m()

        return HttpResponseRedirect(self.object.get_absolute_url())

    def dispatch(self, request, *args, **kwargs):
        return super(ArticleUpdateView, self).dispatch(request, *args, **kwargs)

class ArticleDeleteView(DeleteView):
    model = Artigo
    template_name = "cms/post_comfirm_delete.html"

    def get_success_url(self):
        return reverse("article-list")

    def dispatch(self, request, *args, **kwargs):
        return super(ArticleDeleteView, self).dispatch(request, *args, **kwargs)

class ArticleListView(ListView):
	template_name = 'cms/artigo_list.html'
	model = Artigo
	
	def get_context_data(self, **kwargs):
            context = super().get_context_data(**kwargs)

            return context

class ArticleSearchView(ListView):

    template_name = 'cms/artigo_publish_search.html'

    def get_context_data(self, **kwargs):

        context = super().get_context_data(**kwargs)
        context["artigos"] = context.get("object_list", [])
        context["search_error"] = getattr(self, "search_error", "")
        return context

    def get_queryset(self):
        
        field_dict = dict()
        field_dict['title'] = self.request.GET.get('t') 
        field_dict['sutian'] = self.request.GET.get('s')
        field_dict['valor'] = self.request.GET.get('c')
        field_dict['uri'] = self.request.GET.get('u')
        field_dict['topico'] = self.request.GET.get('e')
        field_dict['name'] = self.request.GET.get('a')

        published_articles = Artigo.objects.filter(
            pk__in=Publicado.objects.values_list("artigo_id", flat=True)
        ).order_by("pk")

        if not any(field_dict.values()):
            return published_articles

        q_article = Artigo.objects.none()
        try:
            if field_dict["title"] or field_dict["sutian"]:
                q_article |= make_set(
                    {key: field_dict[key] for key in ("title", "sutian")},
                    published_articles,
                    "icontains",
                )

            if field_dict["valor"] or field_dict["uri"]:
                q_recurso = make_set(
                    {key: field_dict[key] for key in ("valor", "uri")},
                    Recurso.objects.all(),
                    "icontains",
                )
                q_article |= published_articles.filter(
                    pk__in=Tripla.objects.filter(objeto__in=q_recurso)
                    .values_list("artigo_id", flat=True)
                )

            if field_dict["topico"]:
                q_editorias = make_set(
                    {"topico": field_dict["topico"]},
                    Editoria.objects.all(),
                    "icontains",
                )
                q_article |= published_articles.filter(editoria__in=q_editorias)

            if field_dict["name"]:
                q_creators = make_set(
                    {"name": field_dict["name"]},
                    Creator.objects.all(),
                    "icontains",
                )
                q_article |= published_articles.filter(creators__in=q_creators)
        except SearchSyntaxError as error:
            self.search_error = str(error)
            return Artigo.objects.none()

        return q_article.distinct()
        
def PublishedArticle(request,**kwargs):

    published = get_object_or_404(Publicado, pk=kwargs["pk"])
    concept_uris = Tripla.objects.filter(
        artigo=published.artigo
    ).values_list("objeto__uri", flat=True)
    context = {
        "published": _link_concepts_to_publication_rdf(
            published.html,
            concept_uris,
            reverse("article-rdf", args=[published.pk]),
        )
    }

    return render(request, 'cms/only_render.html', context)

def PublishedRdf(request,**kwargs):

    published = get_object_or_404(Publicado, pk=kwargs["pk"])
    response = HttpResponse(published.rdf_annotation, content_type="application/rdf+xml")
    response["Content-Disposition"] = 'inline; filename="article.rdf"'
    return response

def Menu(request,**kwargs):

    if request.POST.get("artigos_lists"):
        return HttpResponseRedirect(reverse('article-list'))
    elif request.POST.get("publish_search"):
        return HttpResponseRedirect(reverse('article-search'))
    elif request.POST.get("new_article"):
        return HttpResponseRedirect(reverse('article-add'))
    
    return render(request, 'cms/menu.html')
