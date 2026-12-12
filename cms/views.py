from html import escape, unescape
import logging
import re
import unicodedata
import uuid

from django.core.exceptions import ValidationError
from django.shortcuts import get_object_or_404, render
from django.http import HttpResponse, HttpResponseRedirect
from django.template.loader import render_to_string
from django.views.generic.edit import CreateView, UpdateView, DeleteView
from django.urls import reverse
from django.views.generic.list import ListView
from django.db import transaction
from django.db.models import Exists, OuterRef, Q
from cms.forms import ArticleForm
from cms.make_set import SearchSyntaxError, make_set
from cms.models import (
    AIConceptEvidence,
    Artigo,
    Creator,
    Editoria,
    Publicado,
    Recurso,
    Tripla,
)
from cms.annotator import Annotator  # Fornece as operações para consultar e interpretar a ontologia.
from cms.annotator import load_ontology

# Suporte para ler requisições JSON e responder com dados JSON no endpoint do assistente.
import json
from django.http import JsonResponse
# Encapsula a chamada ao Gemini que sugere metadados e conceitos para o artigo.
from cms.ai_assistant import (
    GeminiResponseError,
    GeminiUnavailableError,
    analisar_artigo_com_ia,
)


_LEGACY_RESOURCE_HREF = re.compile(r"href=&lt;[^*&]+ \*([^*]+)\*&gt;")
_ANCHOR_HREF = re.compile(r'(<a\b[^>]*\bhref=["\'])(.*?)(["\'][^>]*>)', re.IGNORECASE)
logger = logging.getLogger(__name__)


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


def _normalize_concept_label(label):
    return " ".join(unicodedata.normalize("NFKC", label).casefold().split())


def _normalize_article_quote(text):
    plain_text = unescape(re.sub(r"<[^>]*>", " ", text))
    return " ".join(unicodedata.normalize("NFKC", plain_text).casefold().split())


def _parse_ai_evidence_payload(request):
    raw_payload = request.POST.get("ai_evidence", "")
    if not raw_payload:
        return None

    try:
        payload = json.loads(raw_payload)
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise ValidationError("As evidências da análise de IA estão inválidas.") from error

    if not isinstance(payload, dict) or not isinstance(
        payload.get("evidencias"),
        list,
    ):
        raise ValidationError("As evidências da análise de IA estão inválidas.")

    try:
        analysis_id = uuid.UUID(payload.get("analysis_id", ""))
    except (AttributeError, TypeError, ValueError) as error:
        raise ValidationError("O identificador da análise de IA está inválido.") from error

    evidence_entries = []
    for evidence in payload["evidencias"]:
        if not isinstance(evidence, dict):
            raise ValidationError("Uma evidência da análise de IA está inválida.")

        concept_label = evidence.get("conceito")
        mention = evidence.get("trecho")
        justification = evidence.get("justificativa", "")
        resource_id = evidence.get("resource_id")
        if (
            not isinstance(concept_label, str)
            or not concept_label.strip()
            or len(concept_label) > 255
            or not isinstance(mention, str)
            or not isinstance(justification, str)
        ):
            raise ValidationError("Uma evidência da análise de IA está inválida.")

        resource = None
        if resource_id is not None:
            if (
                not isinstance(resource_id, int)
                or isinstance(resource_id, bool)
                or resource_id < 1
            ):
                raise ValidationError("Um conceito da análise de IA está inválido.")
            resource = Recurso.objects.filter(
                pk=resource_id,
                uri__startswith="<Class *",
            ).first()
            if resource is None:
                raise ValidationError("Um conceito da análise de IA não existe.")

        evidence_entries.append(
            {
                "concept_label": concept_label,
                "mention": mention,
                "justification": justification,
                "resource": resource,
            }
        )

    return {"analysis_id": analysis_id, "evidencias": evidence_entries}


def _save_ai_evidence(article, evidence_batch, selected_concept_ids, article_text):
    if not evidence_batch or not evidence_batch["evidencias"]:
        return
    if AIConceptEvidence.objects.filter(
        article=article,
        analysis_id=evidence_batch["analysis_id"],
    ).exists():
        return

    selected_ids = {str(concept_id) for concept_id in selected_concept_ids}
    normalized_article_text = _normalize_article_quote(article_text)
    records = []
    for evidence in evidence_batch["evidencias"]:
        resource = evidence["resource"]
        normalized_mention = _normalize_article_quote(evidence["mention"])
        mention_is_verbatim = (
            None
            if not normalized_mention
            else normalized_mention in normalized_article_text
        )
        records.append(
            AIConceptEvidence(
                article=article,
                analysis_id=evidence_batch["analysis_id"],
                concept_label=evidence["concept_label"],
                mention=evidence["mention"],
                mention_is_verbatim=mention_is_verbatim,
                resource=resource,
                suggested_uri=resource.uri if resource else "",
                justification=evidence["justification"],
                accepted=(
                    None
                    if resource is None
                    else str(resource.pk) in selected_ids
                ),
            )
        )

    AIConceptEvidence.objects.bulk_create(records)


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


def _get_related_articles(article):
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
    ranked_articles = []
    for candidate in articles:
        candidate_concepts = concepts_by_article[candidate.pk]
        candidate.shared_concept_count = len(
            article_concepts & candidate_concepts
        )
        relatedness_score = Annotator.get_number_of_brothers(
            article_concepts,
            candidate_concepts,
            ontology_nodes,
        )
        ranked_articles.append((relatedness_score, candidate))
    ranked_articles.sort(key=lambda item: (-item[0], item[1].pk))
    return [candidate for _, candidate in ranked_articles]


class ArticleCreateView(CreateView):
    model = Artigo
    form_class = ArticleForm
    template_name = 'cms/article_form.html'

    @transaction.atomic
    def form_valid(self, form):
        try:
            ai_evidence_batch = _parse_ai_evidence_payload(self.request)
        except ValidationError as error:
            form.add_error(None, error)
            return self.form_invalid(form)

        self.object = form.save(commit=False)
        selected_concept_ids = (
            self.request.POST.getlist("concepts")
            + self.request.POST.getlist("ai_concepts")
        )

        if "annotate" in self.request.POST:
            self.object.annotate(additional_concept_ids=selected_concept_ids)
            form.save_m2m()
        elif "add_concept" in self.request.POST:
            concept = form.cleaned_data["concept_to_add"]
            concept_ids = selected_concept_ids
            if concept is not None:
                concept_ids = concept_ids + [concept.pk]
            self.object.save(concepts=concept_ids)
            form.save_m2m()
        elif "publish" in self.request.POST:
            self.object.save(concepts=selected_concept_ids)
            form.save_m2m()
            html = render_to_string(
                template_name="cms/published.html",
                context={
                    "object": self.object,
                    "related_articles": _get_related_articles(self.object)[:5],
                    "related_concepts": Recurso.objects.filter(
                        pk__in=Tripla.objects.filter(
                            artigo=self.object
                        ).values("objeto_id")
                    ).distinct(),
                    "editor": self.object.editoria.all(),
                    "autors": self.object.creators.all(),
                },
            )
            self.object.publish(html=html)
        else:
            self.object.save(concepts=selected_concept_ids)
            form.save_m2m()
        _save_ai_evidence(
            self.object,
            ai_evidence_batch,
            self.request.POST.getlist("ai_concepts"),
            form.cleaned_data["text"],
        )
        redirect_url = (
            reverse("article-search")
            if "publish" in self.request.POST
            else self.object.get_absolute_url()
        )
        if "add_concept" in self.request.POST:
            redirect_url += "#concepts-heading"
        return HttpResponseRedirect(redirect_url)

    def dispatch(self, request, *args, **kwargs):
        return super(ArticleCreateView, self).dispatch(request, *args, **kwargs)

class ArticleUpdateView(UpdateView):
    model = Artigo
    form_class = ArticleForm
    template_name = 'cms/article_form.html'

    def get_related_articles(self):
        return _get_related_articles(self.object)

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
        try:
            ai_evidence_batch = _parse_ai_evidence_payload(self.request)
        except ValidationError as error:
            form.add_error(None, error)
            return self.form_invalid(form)

        self.object = form.save(commit=False)
        selected_concept_ids = (
            self.request.POST.getlist("concepts")
            + self.request.POST.getlist("ai_concepts")
        )

        if "annotate" in self.request.POST:
            self.object.annotate(additional_concept_ids=selected_concept_ids)
            form.save_m2m()
        elif "add_concept" in self.request.POST:
            concept = form.cleaned_data["concept_to_add"]
            concept_ids = selected_concept_ids
            if concept is not None:
                concept_ids = concept_ids + [concept.pk]
            self.object.save(concepts=concept_ids)
            form.save_m2m()
        elif "publish" in self.request.POST:
            self.object.save(concepts=selected_concept_ids)
            form.save_m2m()
            html = render_to_string(
                template_name="cms/published.html",
                context=self.get_context_data(),
            )
            self.object.publish(html=html)
        else:
            self.object.save(concepts=selected_concept_ids)
            form.save_m2m()

        _save_ai_evidence(
            self.object,
            ai_evidence_batch,
            self.request.POST.getlist("ai_concepts"),
            form.cleaned_data["text"],
        )
        redirect_url = (
            reverse("article-search")
            if "publish" in self.request.POST
            else self.object.get_absolute_url()
        )
        if "add_concept" in self.request.POST:
            redirect_url += "#concepts-heading"
        return HttpResponseRedirect(redirect_url)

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
        context["drafts_only"] = self.request.GET.get("drafts") == "1"
        return context

    def get_queryset(self):
        publications = Publicado.objects.filter(artigo_id=OuterRef("pk"))
        articles = Artigo.objects.annotate(has_publication=Exists(publications))
        if self.request.GET.get("drafts") == "1":
            articles = articles.filter(has_publication=False)
        return articles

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

        article_query = Q(pk__in=[])
        try:
            if field_dict["title"] or field_dict["sutian"]:
                title_query = make_set(
                    {key: field_dict[key] for key in ("title", "sutian")},
                    published_articles,
                    "icontains",
                )
                article_query |= Q(pk__in=title_query.values("pk"))

            if field_dict["valor"] or field_dict["uri"]:
                q_recurso = make_set(
                    {key: field_dict[key] for key in ("valor", "uri")},
                    Recurso.objects.all(),
                    "icontains",
                )
                concept_query = Q(
                    pk__in=Tripla.objects.filter(objeto__in=q_recurso)
                    .values_list("artigo_id", flat=True)
                )
                article_query |= concept_query

            if field_dict["topico"]:
                q_editorias = make_set(
                    {"topico": field_dict["topico"]},
                    Editoria.objects.all(),
                    "icontains",
                )
                editorial_query = Q(editoria__in=q_editorias)
                article_query |= editorial_query

            if field_dict["name"]:
                q_creators = make_set(
                    {"name": field_dict["name"]},
                    Creator.objects.all(),
                    "icontains",
                )
                creator_query = Q(creators__in=q_creators)
                article_query |= creator_query
        except SearchSyntaxError as error:
            self.search_error = str(error)
            return Artigo.objects.none()

        return published_articles.filter(article_query).distinct()
        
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
    
    return render(
        request,
        'cms/menu.html',
        {"lista_editorias": Editoria.objects.all()},
    )

def ai_assistant_view(request):
    """
    Coordena a análise do artigo solicitada pela tela de edição.

    O navegador envia o texto por POST. A view valida a entrada, prepara os
    conceitos da ontologia local, chama o serviço do Gemini e devolve o
    resultado em JSON para o JavaScript da página.
    """
    if request.method != "POST":
        return JsonResponse(
            {"error": "Método não permitido.", "code": "method_not_allowed"},
            status=405,
        )

    if request.content_type == "application/json":
        try:
            data = json.loads(request.body)
        except (json.JSONDecodeError, UnicodeDecodeError):
            return JsonResponse(
                {"error": "Não foi possível ler os dados enviados.", "code": "invalid_json"},
                status=400,
            )
        if not isinstance(data, dict):
            return JsonResponse(
                {"error": "Os dados enviados estão em formato inválido.", "code": "invalid_request"},
                status=400,
            )
        texto_artigo = data.get("text", "")
    else:
        texto_artigo = request.POST.get("text", "")

    if not isinstance(texto_artigo, str) or not texto_artigo.strip():
        return JsonResponse(
            {
                "error": "Digite o texto do artigo antes de solicitar a análise.",
                "code": "empty_article",
            },
            status=400,
        )

    ontology = load_ontology()
    ontology_classes = list(ontology.all_classes)
    concepts_by_label = {}
    ontology_concept_uris = [str(concept) for concept in ontology_classes]
    ontology_nodes_by_uri = {
        str(concept): concept for concept in ontology_classes
    }
    ontology_labels_by_uri = {
        uri: Annotator.zika_ontology_uri_to_text(concept)
        for uri, concept in ontology_nodes_by_uri.items()
    }
    for concept in ontology_classes:
        label = Annotator.zika_ontology_uri_to_text(concept)
        uri = str(concept)
        matches = concepts_by_label.setdefault(
            _normalize_concept_label(label),
            [],
        )
        if (label, uri) not in matches:
            matches.append((label, uri))

    hierarquia_ontologia = [
        {
            "conceito": ontology_labels_by_uri[str(concept)],
            "pais_diretos": sorted(
                {
                    ontology_labels_by_uri[str(parent)]
                    for parent in concept.parents()
                    if str(parent) in ontology_labels_by_uri
                }
            ),
        }
        for concept in ontology_classes
    ]

    resources_by_uri = {}
    for resource in Recurso.objects.filter(uri__in=ontology_concept_uris):
        resources_by_uri.setdefault(resource.uri, []).append(resource)
    conceitos_ontologia = sorted(
        {label for matches in concepts_by_label.values() for label, _ in matches}
    )

    try:
        resultado = dict(
            analisar_artigo_com_ia(
                texto_artigo,
                conceitos_ontologia,
                hierarquia_ontologia,
            )
        )
    except GeminiUnavailableError:
        logger.exception("Gemini assistant request failed for all configured models.")
        return JsonResponse(
            {
                "error": (
                    "O assistente de IA está temporariamente indisponível. "
                    "Tente novamente mais tarde ou continue editando o artigo manualmente."
                ),
                "code": "assistant_unavailable",
            },
            status=503,
        )
    except GeminiResponseError:
        logger.exception("Gemini assistant returned an invalid response.")
        return JsonResponse(
            {
                "error": (
                    "A IA não conseguiu gerar uma resposta válida. "
                    "Tente novamente ou continue editando o artigo manualmente."
                ),
                "code": "invalid_assistant_response",
            },
            status=502,
        )

    conceitos_associaveis = []
    conceitos_nao_vinculados = []
    seen_resource_ids = set()
    resources_by_concept_label = {}
    resolved_suggestions = []
    for suggestion in resultado["conceitos_encontrados"]:
        concept_key = _normalize_concept_label(suggestion)
        matches = concepts_by_label.get(
            concept_key,
            [],
        )
        if len(matches) != 1:
            conceitos_nao_vinculados.append(suggestion)
            continue

        label, uri = matches[0]
        resources = resources_by_uri.get(uri, [])
        if len(resources) != 1:
            conceitos_nao_vinculados.append(suggestion)
            continue

        resource = resources[0]
        resources_by_concept_label[concept_key] = resource
        resolved_suggestions.append((ontology_nodes_by_uri[uri], label))
        if resource.pk not in seen_resource_ids:
            conceitos_associaveis.append(
                {"id": resource.pk, "nome": label}
            )
            seen_resource_ids.add(resource.pk)

    parent_sources = {}
    for concept, label in resolved_suggestions:
        concept_and_parents = {concept}
        Annotator.add_related_concepts(concept.parents(), concept_and_parents)
        for parent in concept_and_parents - {concept}:
            parent_sources.setdefault(str(parent), set()).add(label)

    conceitos_hierarquicos = []
    for uri in sorted(parent_sources):
        source_labels = parent_sources[uri]
        resources = resources_by_uri.get(uri, [])
        if len(resources) != 1:
            continue

        resource = resources[0]
        label = Annotator.zika_ontology_uri_to_text(
            ontology_nodes_by_uri[uri]
        )
        concept_key = _normalize_concept_label(label)
        if concept_key in resources_by_concept_label:
            continue

        resources_by_concept_label[concept_key] = resource
        if resource.pk not in seen_resource_ids:
            conceitos_associaveis.append(
                {"id": resource.pk, "nome": label}
            )
            seen_resource_ids.add(resource.pk)
        conceitos_hierarquicos.append(
            {
                "conceito": label,
                "conceitos_filho": sorted(source_labels),
            }
        )

    resultado["conceitos_associaveis"] = conceitos_associaveis
    resultado["conceitos_hierarquicos"] = conceitos_hierarquicos
    resultado["conceitos_nao_vinculados"] = list(dict.fromkeys(conceitos_nao_vinculados))
    occurrences_by_concept_label = {}
    for occurrence in resultado["ocorrencias_conceitos"]:
        concept_key = _normalize_concept_label(occurrence["conceito"])
        occurrences_by_concept_label.setdefault(concept_key, []).append(
            occurrence["trecho"]
        )

    normalized_article_text = _normalize_article_quote(texto_artigo)
    evidence_rows = []
    seen_evidence = set()
    for suggestion in resultado["conceitos_encontrados"]:
        concept_key = _normalize_concept_label(suggestion)
        resource = resources_by_concept_label.get(concept_key)
        mentions = occurrences_by_concept_label.get(concept_key) or [""]
        for mention in mentions:
            evidence_key = (concept_key, _normalize_article_quote(mention))
            if evidence_key in seen_evidence:
                continue
            seen_evidence.add(evidence_key)
            normalized_mention = _normalize_article_quote(mention)
            evidence_rows.append(
                {
                    "conceito": suggestion,
                    "trecho": mention,
                    "trecho_verbatim": (
                        None
                        if not normalized_mention
                        else normalized_mention in normalized_article_text
                    ),
                    "justificativa": resultado["justificativas"].get(
                        suggestion,
                        "",
                    ),
                    "resource_id": resource.pk if resource else None,
                    "uri": resource.uri if resource else "",
                }
            )

    analysis_id = uuid.uuid4()
    resultado.pop("ocorrencias_conceitos")
    resultado["analysis_id"] = str(analysis_id)
    resultado["evidencias_conceitos"] = evidence_rows

    matched_concept_ids = Artigo(text=texto_artigo).get_matched_concept_ids()
    assistant_concept_ids = {
        concept["id"] for concept in conceitos_associaveis
    }
    resultado["comparacao_string_matching"] = {
        "em_comum": len(assistant_concept_ids & matched_concept_ids),
        "somente_ia": len(assistant_concept_ids - matched_concept_ids),
    }
    resultado["conceitos_em_comum_ids"] = sorted(
        assistant_concept_ids & matched_concept_ids
    )
    return JsonResponse(resultado)


def string_matching_view(request):
    if request.method != "POST":
        return JsonResponse(
            {"error": "Método não permitido.", "code": "method_not_allowed"},
            status=405,
        )

    if request.content_type == "application/json":
        try:
            data = json.loads(request.body)
        except (json.JSONDecodeError, UnicodeDecodeError):
            return JsonResponse(
                {"error": "Não foi possível ler os dados enviados.", "code": "invalid_json"},
                status=400,
            )
        if not isinstance(data, dict):
            return JsonResponse(
                {"error": "Os dados enviados estão em formato inválido.", "code": "invalid_request"},
                status=400,
            )
        texto_artigo = data.get("text", "")
    else:
        texto_artigo = request.POST.get("text", "")

    if not isinstance(texto_artigo, str) or not texto_artigo.strip():
        return JsonResponse(
            {
                "error": "Digite o texto do artigo antes de executar o String Matching.",
                "code": "empty_article",
            },
            status=400,
        )

    matched_ids = Artigo(text=texto_artigo).get_matched_concept_ids()
    concepts = Recurso.objects.filter(pk__in=matched_ids).order_by("valor", "pk")
    return JsonResponse(
        {
            "conceitos_encontrados": [
                {
                    "id": concept.pk,
                    "nome": concept.valor,
                    "uri": concept.uri,
                }
                for concept in concepts
            ]
        }
    )