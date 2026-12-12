import json
import os
import uuid
from types import SimpleNamespace
from unittest.mock import Mock, patch

from rdflib import Graph

from django.test import SimpleTestCase, TestCase
from django.template.loader import get_template, render_to_string
from django.urls import reverse

from google.genai._interactions import APIError as GeminiAPIError

from cms.annotator import Annotator, load_ontology
from cms.ai_assistant import (
    DEFAULT_GEMINI_FALLBACK_MODELS,
    DEFAULT_GEMINI_MODEL,
    GeminiResponseError,
    GeminiUnavailableError,
    _configured_models,
    analisar_artigo_com_ia,
)
from cms.make_set import SearchSyntaxError, parse_search_expression
from cms.models import (
    AIConceptEvidence,
    Artigo,
    Creator,
    Editoria,
    Namespace,
    Publicado,
    Recurso,
    Tripla,
)
from cms.views import ArticleUpdateView


class AIAssistantServiceTests(SimpleTestCase):
    def test_analysis_uses_interactions_api_and_parses_json(self):
        response_data = {
            "titulo_sugerido": "Título",
            "sutian_sugerido": "Subtítulo",
            "conceitos_encontrados": ["Saúde"],
            "justificativas": {"Saúde": "O texto aborda saúde pública."},
            "ocorrencias_conceitos": [
                {"conceito": "Saúde", "trecho": "saúde pública"}
            ],
        }
        ontology_hierarchy = [
            {"conceito": "Saúde", "pais_diretos": ["Medicina"]}
        ]
        with (
            patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}, clear=True),
            patch("cms.ai_assistant.genai.Client") as client_class,
        ):
            client_class.return_value.interactions.create.return_value = (
                SimpleNamespace(output_text=json.dumps(response_data))
            )

            result = analisar_artigo_com_ia(
                "Texto do artigo",
                ["Saúde"],
                ontology_hierarchy,
            )

        self.assertEqual(result, response_data)
        client_class.return_value.interactions.create.assert_called_once()
        self.assertIn(
            json.dumps(ontology_hierarchy, ensure_ascii=False),
            client_class.return_value.interactions.create.call_args.kwargs["input"],
        )
        self.assertEqual(
            client_class.return_value.interactions.create.call_args.kwargs["model"],
            DEFAULT_GEMINI_MODEL,
        )
        self.assertNotIn(
            "response_mime_type",
            client_class.return_value.interactions.create.call_args.kwargs,
        )
        self.assertEqual(
            client_class.return_value.interactions.create.call_args.kwargs[
                "api_version"
            ],
            "v1beta",
        )

    def test_analysis_tries_configured_fallback_model(self):
        response_data = {
            "titulo_sugerido": "Título",
            "sutian_sugerido": "Subtítulo",
            "conceitos_encontrados": [],
            "justificativas": {},
            "ocorrencias_conceitos": [],
        }
        with (
            patch.dict(
                os.environ,
                {
                    "GEMINI_API_KEY": "test-key",
                    "GEMINI_FALLBACK_MODEL": "fallback-model",
                },
                clear=True,
            ),
            patch("cms.ai_assistant.genai.Client") as client_class,
        ):
            interaction = client_class.return_value.interactions.create
            interaction.side_effect = [
                GeminiAPIError("Unavailable", request=Mock(), body={}),
                SimpleNamespace(output_text=json.dumps(response_data)),
            ]

            result = analisar_artigo_com_ia("Texto do artigo", [])

        self.assertEqual(result, response_data)
        self.assertEqual(
            [call.kwargs["model"] for call in interaction.call_args_list],
            [DEFAULT_GEMINI_MODEL, "fallback-model"],
        )

    def test_analysis_uses_default_fallback_when_primary_is_unavailable(self):
        response_data = {
            "titulo_sugerido": "Título",
            "sutian_sugerido": "Subtítulo",
            "conceitos_encontrados": [],
            "justificativas": {},
            "ocorrencias_conceitos": [],
        }
        with (
            patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}, clear=True),
            patch("cms.ai_assistant.genai.Client") as client_class,
        ):
            interaction = client_class.return_value.interactions.create
            interaction.side_effect = [
                GeminiAPIError("Temporarily unavailable", request=Mock(), body={}),
                GeminiAPIError("Temporarily unavailable", request=Mock(), body={}),
                SimpleNamespace(output_text=json.dumps(response_data)),
            ]

            result = analisar_artigo_com_ia("Texto do artigo", [])

        self.assertEqual(result, response_data)
        self.assertEqual(
            [call.kwargs["model"] for call in interaction.call_args_list],
            [DEFAULT_GEMINI_MODEL, *DEFAULT_GEMINI_FALLBACK_MODELS],
        )

    def test_configured_primary_model_uses_default_fallback(self):
        with patch.dict(os.environ, {"GEMINI_MODEL": "custom-primary"}, clear=True):
            self.assertEqual(
                _configured_models(),
                ["custom-primary", *DEFAULT_GEMINI_FALLBACK_MODELS],
            )

    def test_multiple_configured_fallback_models_are_supported(self):
        with patch.dict(
            os.environ,
            {
                "GEMINI_MODEL": "custom-primary",
                "GEMINI_FALLBACK_MODELS": "backup-one, backup-two",
            },
            clear=True,
        ):
            self.assertEqual(
                _configured_models(),
                ["custom-primary", "backup-one", "backup-two"],
            )

    def test_analysis_reports_when_no_api_key_is_configured(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(GeminiUnavailableError):
                analisar_artigo_com_ia("Texto do artigo", [])

    def test_analysis_rejects_invalid_response_shape(self):
        with (
            patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}, clear=True),
            patch("cms.ai_assistant.genai.Client") as client_class,
        ):
            client_class.return_value.interactions.create.return_value = (
                SimpleNamespace(output_text='{"titulo_sugerido": "Título"}')
            )

            with self.assertRaises(GeminiResponseError):
                analisar_artigo_com_ia("Texto do artigo", [])


class OntologyDataTests(TestCase):
    def test_migration_loads_local_ontology_resources(self):
        self.assertGreaterEqual(Namespace.objects.count(), 2)
        self.assertGreater(Recurso.objects.count(), 0)
        self.assertTrue(
            Recurso.objects.filter(
                uri="<Property *http://purl.org/ao/hasTopic*>"
            ).exists()
        )


class AnnotationTests(TestCase):
    def setUp(self):
        self.namespace = Namespace.objects.create(ns_ref="https://example.test/", rdf="")
        self.predicate = Recurso.objects.filter(
            uri="<Property *http://purl.org/ao/hasTopic*>"
        ).first()
        if self.predicate is None:
            self.predicate = Recurso.objects.create(
                namespace=self.namespace,
                uri="<Property *http://purl.org/ao/hasTopic*>",
                valor="hasTopic",
            )
        self.first_concept = Recurso.objects.create(
            namespace=self.namespace,
            uri="<Class *https://example.test/first*>",
            valor="First",
        )
        self.second_concept = Recurso.objects.create(
            namespace=self.namespace,
            uri="<Class *https://example.test/second*>",
            valor="Second",
        )

    def test_concept_updates_keep_and_remove_correct_resources(self):
        article = Artigo.objects.create(title="Article", text="Text")
        article.save(concepts=[self.first_concept.pk])
        article.save(concepts=[self.first_concept.pk, self.second_concept.pk])

        article.save(concepts=[self.second_concept.pk])

        triples = Tripla.objects.filter(artigo=article)
        self.assertEqual(triples.count(), 1)
        self.assertEqual(triples.get().objeto_id, self.second_concept.pk)
        self.assertEqual(triples.get().predicado_id, self.predicate.pk)

    def test_concept_matching_needs_no_external_nltk_data(self):
        concepts = Annotator.get_article_concepts(
            ["Zika vírus", "febre alta"],
            "<p>O ZIKA vírus causa febre alta.</p>",
        )

        self.assertEqual(concepts, [["Zika", "vírus"], ["febre", "alta"]])

    def test_article_matching_handles_hyphenated_ontology_labels(self):
        concept = next(
            concept
            for concept in load_ontology().all_classes
            if Annotator.zika_ontology_uri_to_text(concept) == "RT-PCR"
        )
        resource = Recurso.objects.get(uri=str(concept))

        for text in ("RT-PCR", "RT PCR"):
            with self.subTest(text=text):
                matched_ids = Artigo(text=text).get_matched_concept_ids()

                self.assertIn(resource.pk, matched_ids)

    def test_article_annotation_loads_ontology_from_project_path(self):
        leaf = Annotator.get_reifications(load_ontology())[0]
        concept_name = Annotator.zika_ontology_uri_to_text(leaf)
        article = Artigo.objects.create(title="Article", text=concept_name)

        article.annotate()

        self.assertTrue(Tripla.objects.filter(artigo=article).exists())

    def test_annotation_merges_assistant_concepts_with_text_matches(self):
        leaf = Annotator.get_reifications(load_ontology())[0]
        matched_concept = Recurso.objects.get(uri=str(leaf))
        article = Artigo.objects.create(
            title="Article",
            text=Annotator.zika_ontology_uri_to_text(leaf),
        )

        article.annotate(additional_concept_ids=[self.first_concept.pk])

        annotated_ids = set(
            Tripla.objects.filter(artigo=article).values_list("objeto_id", flat=True)
        )
        self.assertIn(matched_concept.pk, annotated_ids)
        self.assertIn(self.first_concept.pk, annotated_ids)

    def test_annotation_count_equals_text_matches_plus_ai_only_concepts(self):
        leaves = Annotator.get_reifications(load_ontology())
        text_matched_leaf = next(leaf for leaf in leaves if leaf.parents())
        article_text = Annotator.zika_ontology_uri_to_text(text_matched_leaf)
        string_matching_ids = Artigo(
            text=article_text
        ).get_matched_concept_ids()

        text_matched_ai_concepts = {text_matched_leaf}
        Annotator.add_related_concepts(
            text_matched_leaf.parents(),
            text_matched_ai_concepts,
        )
        ai_concept_ids = set(
            Recurso.objects.filter(
                uri__in=[str(concept) for concept in text_matched_ai_concepts]
            ).values_list("pk", flat=True)
        )

        ai_only_concepts = None
        for leaf in leaves:
            candidate_concepts = {leaf}
            Annotator.add_related_concepts(leaf.parents(), candidate_concepts)
            candidate_ids = set(
                Recurso.objects.filter(
                    uri__in=[str(concept) for concept in candidate_concepts]
                ).values_list("pk", flat=True)
            )
            if candidate_ids - string_matching_ids:
                ai_only_concepts = candidate_ids
                break

        self.assertIsNotNone(ai_only_concepts)
        ai_concept_ids.update(ai_only_concepts)
        ai_only_ids = ai_concept_ids - string_matching_ids
        expected_ids = string_matching_ids | ai_concept_ids
        article = Artigo.objects.create(title="Article", text=article_text)

        article.annotate(additional_concept_ids=ai_concept_ids)

        annotated_ids = set(
            Tripla.objects.filter(artigo=article).values_list("objeto_id", flat=True)
        )
        self.assertSetEqual(annotated_ids, expected_ids)
        self.assertEqual(
            len(annotated_ids),
            len(string_matching_ids) + len(ai_only_ids),
        )

    def test_publish_stores_rdf_without_temporary_files(self):
        article = Artigo.objects.create(title="Article", text="Text")
        article.creators.add(
            Creator.objects.create(name="Reporter", email="https://example.test")
        )
        Tripla.objects.create(
            artigo=article,
            predicado=self.predicate,
            objeto=self.first_concept,
        )

        publication = article.publish(html="<p>Published article</p>")

        self.assertIsInstance(publication, Publicado)
        graph = Graph().parse(data=publication.rdf_annotation, format="xml")
        rows = list(
            graph.query(
                "SELECT ?topic WHERE { ?annotation "
                "<http://purl.org/ao/core/hasTopic> ?topic }"
            )
        )
        self.assertEqual(str(rows[0].topic), "https://example.test/first")


class SearchTests(TestCase):
    def setUp(self):
        self.zika_dengue = Artigo.objects.create(title="Zika dengue")
        self.zika_fever = Artigo.objects.create(title="Zika febre")
        self.dengue_fever = Artigo.objects.create(title="Dengue febre")
        self.yellow_fever = Artigo.objects.create(title="Febre amarela")

    def test_boolean_search_respects_precedence_and_parentheses(self):
        query = parse_search_expression("Zika & dengue | febre", "title", "icontains")
        self.assertSetEqual(
            set(Artigo.objects.filter(query).values_list("pk", flat=True)),
            {self.zika_dengue.pk, self.zika_fever.pk, self.dengue_fever.pk, self.yellow_fever.pk},
        )

        query = parse_search_expression(
            "(Zika | dengue) & febre", "title", "icontains"
        )
        self.assertSetEqual(
            set(Artigo.objects.filter(query).values_list("pk", flat=True)),
            {self.zika_fever.pk, self.dengue_fever.pk},
        )

    def test_quoted_phrase_and_malformed_expression(self):
        query = parse_search_expression('"Febre amarela"', "title", "icontains")
        self.assertQuerySetEqual(
            Artigo.objects.filter(query),
            [self.yellow_fever],
        )

        with self.assertRaises(SearchSyntaxError):
            parse_search_expression("(Zika | dengue", "title", "icontains")


class RouteTests(TestCase):
    def test_root_redirects_to_the_main_menu(self):
        response = self.client.get("/")

        self.assertRedirects(response, reverse("menu"))

    def test_article_form_displays_text_character_and_word_counters(self):
        response = self.client.get(reverse("article-add"))

        self.assertContains(response, 'id="article-character-count"')
        self.assertContains(response, 'id="article-word-count"')
        self.assertContains(
            response,
            "caracteres (sem espaços e quebras de linha)",
        )
        self.assertNotContains(response, "caracteres (com espaços)")

    def test_menu_displays_registered_editorial_categories(self):
        health = Editoria.objects.create(topico="Saúde")
        science = Editoria.objects.create(topico="Ciência")

        response = self.client.get(reverse("menu"))

        self.assertEqual(response.status_code, 200)
        self.assertSetEqual(
            set(response.context["lista_editorias"].values_list("pk", flat=True)),
            {health.pk, science.pk},
        )
        self.assertContains(response, "Saúde")
        self.assertContains(response, "Ciência")
        self.assertNotContains(response, "Nenhuma editoria cadastrada ainda.")

    def test_ai_assistant_returns_suggestions_as_json(self):
        result = {
            "titulo_sugerido": "Título",
            "sutian_sugerido": "Subtítulo",
            "conceitos_encontrados": [],
            "justificativas": {},
            "ocorrencias_conceitos": [],
        }
        with (
            patch("cms.views.load_ontology"),
            patch("cms.views.Annotator.get_reifications", return_value=[]),
            patch("cms.views.Artigo.get_matched_concept_ids", return_value=set()),
            patch("cms.views.analisar_artigo_com_ia", return_value=result) as analyze,
        ):
            response = self.client.post(
                reverse("ai-assistant"),
                data=json.dumps({"text": "Texto do artigo"}),
                content_type="application/json",
            )

        self.assertEqual(response.status_code, 200)
        response_data = response.json()
        self.assertEqual(response_data["conceitos_encontrados"], [])
        self.assertEqual(response_data["conceitos_associaveis"], [])
        self.assertEqual(response_data["conceitos_hierarquicos"], [])
        self.assertEqual(response_data["conceitos_nao_vinculados"], [])
        self.assertEqual(response_data["evidencias_conceitos"], [])
        self.assertEqual(
            response_data["comparacao_string_matching"],
            {"em_comum": 0, "somente_ia": 0},
        )
        self.assertEqual(response_data["conceitos_em_comum_ids"], [])
        uuid.UUID(response_data["analysis_id"])
        analyze.assert_called_once_with("Texto do artigo", [], [])

    def test_ai_assistant_resolves_only_known_ontology_concepts(self):
        ontology = load_ontology()
        concept = next(
            concept
            for concept in ontology.all_classes
            if concept.parents() and concept.children()
        )
        concept_name = Annotator.zika_ontology_uri_to_text(concept)
        resource = Recurso.objects.get(uri=str(concept))
        parents = set()
        Annotator.add_related_concepts(concept.parents(), parents)
        expected_parent_resources = {
            Recurso.objects.get(uri=str(parent)).pk
            for parent in parents
            if Recurso.objects.filter(uri=str(parent)).count() == 1
        }
        expected_assistant_ids = expected_parent_resources | {resource.pk}
        ontology_classes = list(ontology.all_classes)
        ontology_labels_by_uri = {
            str(entity): Annotator.zika_ontology_uri_to_text(entity)
            for entity in ontology_classes
        }
        expected_hierarchy_edges = {
            (
                ontology_labels_by_uri[str(entity)],
                ontology_labels_by_uri[str(parent)],
            )
            for entity in ontology_classes
            for parent in entity.parents()
            if str(parent) in ontology_labels_by_uri
        }
        result = {
            "titulo_sugerido": "Título",
            "sutian_sugerido": "Subtítulo",
            "conceitos_encontrados": [concept_name, "Conceito inexistente"],
            "justificativas": {},
            "ocorrencias_conceitos": [
                {"conceito": concept_name, "trecho": "Texto do artigo"},
                {"conceito": "Conceito inexistente", "trecho": ""},
            ],
        }
        with (
            patch("cms.views.load_ontology", return_value=ontology),
            patch(
                "cms.views.Artigo.get_matched_concept_ids",
                return_value=expected_parent_resources,
            ),
            patch(
                "cms.views.analisar_artigo_com_ia",
                return_value=result,
            ) as analyze,
        ):
            response = self.client.post(
                reverse("ai-assistant"),
                data=json.dumps({"text": "Texto do artigo"}),
                content_type="application/json",
            )

        self.assertEqual(response.status_code, 200)
        response_data = response.json()
        analysis_args = analyze.call_args.args
        self.assertEqual(analysis_args[0], "Texto do artigo")
        self.assertSetEqual(
            set(analysis_args[1]),
            set(ontology_labels_by_uri.values()),
        )
        self.assertSetEqual(
            {
                (concept["conceito"], parent)
                for concept in analysis_args[2]
                for parent in concept["pais_diretos"]
            },
            expected_hierarchy_edges,
        )
        associated_ids = {
            concept["id"] for concept in response_data["conceitos_associaveis"]
        }
        self.assertSetEqual(associated_ids, expected_assistant_ids)
        self.assertEqual(
            {
                concept["conceito"]
                for concept in response_data["conceitos_hierarquicos"]
            },
            {
                Annotator.zika_ontology_uri_to_text(parent)
                for parent in parents
                if Recurso.objects.filter(uri=str(parent)).count() == 1
            },
        )
        self.assertEqual(
            response_data["conceitos_nao_vinculados"],
            ["Conceito inexistente"],
        )
        self.assertEqual(
            response_data["comparacao_string_matching"],
            {"em_comum": len(expected_parent_resources), "somente_ia": 1},
        )
        self.assertEqual(
            response_data["conceitos_em_comum_ids"],
            sorted(expected_parent_resources),
        )
        self.assertEqual(
            response_data["evidencias_conceitos"],
            [
                {
                    "conceito": concept_name,
                    "trecho": "Texto do artigo",
                    "trecho_verbatim": True,
                    "justificativa": "",
                    "resource_id": resource.pk,
                    "uri": resource.uri,
                },
                {
                    "conceito": "Conceito inexistente",
                    "trecho": "",
                    "trecho_verbatim": None,
                    "justificativa": "",
                    "resource_id": None,
                    "uri": "",
                },
            ],
        )

    def test_ai_assistant_returns_friendly_error_when_service_is_unavailable(self):
        with (
            patch("cms.views.load_ontology"),
            patch("cms.views.Annotator.get_reifications", return_value=[]),
            patch(
                "cms.views.analisar_artigo_com_ia",
                side_effect=GeminiUnavailableError("sensitive provider detail"),
            ),
        ):
            response = self.client.post(
                reverse("ai-assistant"),
                data=json.dumps({"text": "Texto do artigo"}),
                content_type="application/json",
            )

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["code"], "assistant_unavailable")
        self.assertNotContains(response, "sensitive provider detail", status_code=503)
        self.assertContains(response, "continue editando", status_code=503)

    def test_ai_assistant_returns_friendly_error_for_invalid_service_response(self):
        with (
            patch("cms.views.load_ontology"),
            patch("cms.views.Annotator.get_reifications", return_value=[]),
            patch(
                "cms.views.analisar_artigo_com_ia",
                side_effect=GeminiResponseError("invalid upstream payload"),
            ),
        ):
            response = self.client.post(
                reverse("ai-assistant"),
                data=json.dumps({"text": "Texto do artigo"}),
                content_type="application/json",
            )

        self.assertEqual(response.status_code, 502)
        self.assertEqual(response.json()["code"], "invalid_assistant_response")
        self.assertNotContains(response, "invalid upstream payload", status_code=502)

    def test_ai_assistant_rejects_invalid_json_and_non_string_text(self):
        invalid_json = self.client.post(
            reverse("ai-assistant"),
            data="{",
            content_type="application/json",
        )
        non_string_text = self.client.post(
            reverse("ai-assistant"),
            data=json.dumps({"text": 42}),
            content_type="application/json",
        )

        self.assertEqual(invalid_json.status_code, 400)
        self.assertEqual(invalid_json.json()["code"], "invalid_json")
        self.assertEqual(non_string_text.status_code, 400)
        self.assertEqual(non_string_text.json()["code"], "empty_article")

    def attach_concept(self, article, concept):
        predicate_uri = "<Property *http://purl.org/ao/hasTopic*>"
        predicate = Recurso.objects.filter(uri=predicate_uri).first()
        if predicate is None:
            predicate = Recurso.objects.create(
                namespace=concept.namespace,
                uri=predicate_uri,
                valor="hasTopic",
            )
        Tripla.objects.create(
            artigo=article,
            predicado=predicate,
            objeto=concept,
        )

    def test_article_edit_shows_annotation_count_with_pluralization(self):
        article = Artigo.objects.create(title="Article", text="Article text")
        response = self.client.get(reverse("article-edit", args=[article.pk]))
        self.assertContains(response, "0 conceitos associados")

        first_concept = Recurso.objects.create(
            namespace=Namespace.objects.first(),
            uri="<Class *https://example.test/first*>",
            valor="First",
        )
        self.attach_concept(article, first_concept)
        response = self.client.get(reverse("article-edit", args=[article.pk]))
        self.assertContains(response, "1 conceito associado")

        second_concept = Recurso.objects.create(
            namespace=Namespace.objects.first(),
            uri="<Class *https://example.test/second*>",
            valor="Second",
        )
        self.attach_concept(article, second_concept)
        response = self.client.get(reverse("article-edit", args=[article.pk]))
        self.assertContains(response, "2 conceitos associados")

    def test_string_matching_endpoint_returns_ontology_matches_for_preview(self):
        leaf = Annotator.get_reifications(load_ontology())[0]
        concept_name = Annotator.zika_ontology_uri_to_text(leaf)
        resource = Recurso.objects.get(uri=str(leaf))

        response = self.client.post(
            reverse("string-matching"),
            data=json.dumps({"text": concept_name}),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn(
            {"id": resource.pk, "nome": resource.valor, "uri": resource.uri},
            response.json()["conceitos_encontrados"],
        )

    def test_string_matching_endpoint_rejects_empty_text(self):
        response = self.client.post(
            reverse("string-matching"),
            data=json.dumps({"text": "  "}),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["code"], "empty_article")

    def test_article_edit_separates_string_matching_and_ai_previews(self):
        article = Artigo.objects.create(title="Article", text="Article text")

        response = self.client.get(reverse("article-edit", args=[article.pk]))

        self.assertContains(response, 'id="btn-string-matching"')
        self.assertContains(response, 'id="matching-results"')
        self.assertContains(response, 'id="btn-ia-assistant"')
        self.assertContains(response, 'id="ia-results"')

    def test_search_combines_filters_from_all_field_groups(self):
        article = Artigo.objects.create(title="Zika prevention", text="Article text")
        concept = Recurso.objects.create(
            namespace=Namespace.objects.first(),
            uri="<Class *https://example.test/fever*>",
            valor="Febre",
        )
        self.attach_concept(article, concept)
        article.editoria.add(Editoria.objects.create(topico="Health"))
        article.creators.add(
            Creator.objects.create(
                name="Reporter",
                email="https://example.test/reporter",
            )
        )
        Publicado.objects.create(
            artigo=article,
            html="<p>Published article</p>",
            rdf_annotation="",
        )

        response = self.client.get(
            reverse("article-search"),
            {"t": "Zika", "c": "Febre", "e": "Health", "a": "Reporter"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(list(response.context["artigos"]), [article])

    def test_article_update_includes_ai_checked_concepts_when_annotating(self):
        article = Artigo.objects.create(title="Before", text="Before text")
        editorial = Editoria.objects.create(topico="Health")
        creator = Creator.objects.create(
            name="Reporter",
            email="https://example.test/reporter",
        )
        concept = Recurso.objects.create(
            namespace=Namespace.objects.first(),
            uri="<Class *https://example.test/assistant-concept*>",
            valor="Assistant concept",
        )

        response = self.client.post(
            reverse("article-edit", args=[article.pk]),
            {
                "title": "After",
                "sutian": "",
                "text": "Text without a matching ontology term.",
                "editoria": [editorial.pk],
                "creators": [creator.pk],
                "concept_to_add": concept.pk,
                "concepts": [],
                "ai_concepts": [concept.pk],
                "annotate": "Anotar conceitos",
            },
        )

        self.assertEqual(response.status_code, 302)
        self.assertTrue(
            Tripla.objects.filter(artigo=article, objeto=concept).exists()
        )

    def test_article_update_readds_text_matched_concepts_when_annotating(self):
        ontology_concepts = {
            Annotator.zika_ontology_uri_to_text(concept).casefold(): concept
            for concept in Annotator.get_reifications(load_ontology())
        }
        zika = ontology_concepts["zika"]
        zika_virus = ontology_concepts["zika vírus"]
        concepts = [
            Recurso.objects.get(uri=str(zika)),
            Recurso.objects.get(uri=str(zika_virus)),
        ]
        article = Artigo.objects.create(title="Before", text="Before text")
        unmatched_concept = Recurso.objects.create(
            namespace=Namespace.objects.first(),
            uri="<Class *https://example.test/unmatched*>",
            valor="Unmatched",
        )
        for concept in [*concepts, unmatched_concept]:
            self.attach_concept(article, concept)
        editorial = Editoria.objects.create(topico="Health")
        creator = Creator.objects.create(
            name="Reporter",
            email="https://example.test/reporter",
        )

        response = self.client.post(
            reverse("article-edit", args=[article.pk]),
            {
                "title": "After",
                "sutian": "",
                "text": "Zika vírus",
                "editoria": [editorial.pk],
                "creators": [creator.pk],
                "concept_to_add": "",
                "concepts": [],
                "ai_concepts": [],
                "annotate": "",
            },
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            set(
                Tripla.objects.filter(artigo=article).values_list(
                    "objeto_id",
                    flat=True,
                )
            ).intersection(concept.pk for concept in concepts),
            {concept.pk for concept in concepts},
        )
        self.assertFalse(
            Tripla.objects.filter(
                artigo=article,
                objeto=unmatched_concept,
            ).exists()
        )

    def test_article_update_readds_internal_text_matched_concepts_when_annotating(self):
        treatment = next(
            concept
            for concept in load_ontology().all_classes
            if concept.children()
            and Annotator.zika_ontology_uri_to_text(concept) == "Tratamento"
        )
        concept = Recurso.objects.get(uri=str(treatment))
        article = Artigo.objects.create(title="Before", text="Before text")
        self.attach_concept(article, concept)
        editorial = Editoria.objects.create(topico="Health")
        creator = Creator.objects.create(
            name="Reporter",
            email="https://example.test/reporter",
        )

        response = self.client.post(
            reverse("article-edit", args=[article.pk]),
            {
                "title": "After",
                "sutian": "",
                "text": "O tratamento foi iniciado.",
                "editoria": [editorial.pk],
                "creators": [creator.pk],
                "concept_to_add": "",
                "concepts": [],
                "ai_concepts": [],
                "annotate": "",
            },
        )

        self.assertEqual(response.status_code, 302)
        self.assertTrue(
            Tripla.objects.filter(artigo=article, objeto=concept).exists()
        )

    def test_article_update_publishes_and_redirects_to_published_list(self):
        article = Artigo.objects.create(title="Before", text="Article text")
        editorial = Editoria.objects.create(topico="Health")
        creator = Creator.objects.create(
            name="Reporter",
            email="https://example.test/reporter",
        )

        response = self.client.post(
            reverse("article-edit", args=[article.pk]),
            {
                "title": "After",
                "sutian": "",
                "text": "Updated article text",
                "editoria": [editorial.pk],
                "creators": [creator.pk],
                "concept_to_add": "",
                "concepts": [],
                "ai_concepts": [],
                "publish": "",
            },
        )

        self.assertRedirects(response, reverse("article-search"))
        self.assertEqual(Publicado.objects.filter(artigo=article).count(), 1)

    def test_article_update_records_ai_evidence_and_review_decisions(self):
        article = Artigo.objects.create(title="Before", text="Before text")
        editorial = Editoria.objects.create(topico="Health")
        creator = Creator.objects.create(
            name="Reporter",
            email="https://example.test/reporter",
        )
        accepted_resource = Recurso.objects.create(
            namespace=Namespace.objects.first(),
            uri="<Class *https://example.test/accepted*>",
            valor="Accepted concept",
        )
        rejected_resource = Recurso.objects.create(
            namespace=Namespace.objects.first(),
            uri="<Class *https://example.test/rejected*>",
            valor="Rejected concept",
        )
        analysis_id = uuid.uuid4()
        evidence_payload = {
            "analysis_id": str(analysis_id),
            "evidencias": [
                {
                    "conceito": "Accepted concept",
                    "trecho": "Zika foi detectado",
                    "justificativa": "O artigo trata do vírus.",
                    "resource_id": accepted_resource.pk,
                    "aceito": True,
                },
                {
                    "conceito": "Rejected concept",
                    "trecho": "Trecho inexistente",
                    "justificativa": "Sugestão incorreta.",
                    "resource_id": rejected_resource.pk,
                    "aceito": False,
                },
                {
                    "conceito": "Unlinked concept",
                    "trecho": "",
                    "justificativa": "Conceito sem URI.",
                    "resource_id": None,
                    "aceito": None,
                },
            ],
        }

        response = self.client.post(
            reverse("article-edit", args=[article.pk]),
            {
                "title": "After",
                "sutian": "",
                "text": "<p>O Zika foi detectado.</p>",
                "editoria": [editorial.pk],
                "creators": [creator.pk],
                "concept_to_add": "",
                "concepts": [],
                "ai_concepts": [accepted_resource.pk],
                "annotate": "Anotar conceitos",
                "ai_evidence": json.dumps(evidence_payload),
            },
        )

        self.assertEqual(response.status_code, 302)
        evidence_by_label = {
            evidence.concept_label: evidence
            for evidence in AIConceptEvidence.objects.filter(
                article=article,
                analysis_id=analysis_id,
            )
        }
        self.assertEqual(set(evidence_by_label), {
            "Accepted concept",
            "Rejected concept",
            "Unlinked concept",
        })
        accepted = evidence_by_label["Accepted concept"]
        self.assertEqual(accepted.resource, accepted_resource)
        self.assertEqual(accepted.suggested_uri, accepted_resource.uri)
        self.assertTrue(accepted.accepted)
        self.assertTrue(accepted.mention_is_verbatim)

        rejected = evidence_by_label["Rejected concept"]
        self.assertEqual(rejected.resource, rejected_resource)
        self.assertFalse(rejected.accepted)
        self.assertFalse(rejected.mention_is_verbatim)

        unlinked = evidence_by_label["Unlinked concept"]
        self.assertIsNone(unlinked.resource)
        self.assertEqual(unlinked.suggested_uri, "")
        self.assertIsNone(unlinked.accepted)
        self.assertIsNone(unlinked.mention_is_verbatim)

    def test_article_create_saves_ai_checked_concepts(self):
        editorial = Editoria.objects.create(topico="Health")
        creator = Creator.objects.create(
            name="Reporter",
            email="https://example.test/reporter",
        )
        concept = Recurso.objects.create(
            namespace=Namespace.objects.first(),
            uri="<Class *https://example.test/assistant-concept*>",
            valor="Assistant concept",
        )

        response = self.client.post(
            reverse("article-add"),
            {
                "title": "New article",
                "sutian": "",
                "text": "Text without a matching ontology term.",
                "editoria": [editorial.pk],
                "creators": [creator.pk],
                "concept_to_add": concept.pk,
                "concepts": [],
                "ai_concepts": [concept.pk],
            },
        )

        self.assertEqual(response.status_code, 302)
        article = Artigo.objects.get(title="New article")
        self.assertTrue(
            Tripla.objects.filter(artigo=article, objeto=concept).exists()
        )

    def test_article_create_annotates_text_matches_when_button_value_is_empty(self):
        editorial = Editoria.objects.create(topico="Health")
        creator = Creator.objects.create(
            name="Reporter",
            email="https://example.test/reporter",
        )

        response = self.client.post(
            reverse("article-add"),
            {
                "title": "New article",
                "sutian": "",
                "text": "Tratamento",
                "editoria": [editorial.pk],
                "creators": [creator.pk],
                "concept_to_add": "",
                "concepts": [],
                "ai_concepts": [],
                "annotate": "",
            },
        )

        article = Artigo.objects.get(title="New article")
        concept = Recurso.objects.get(valor="Tratamento")
        self.assertEqual(response.status_code, 302)
        self.assertTrue(
            Tripla.objects.filter(artigo=article, objeto=concept).exists()
        )

    def test_article_create_publishes_and_redirects_to_published_list(self):
        editorial = Editoria.objects.create(topico="Health")
        creator = Creator.objects.create(
            name="Reporter",
            email="https://example.test/reporter",
        )

        response = self.client.post(
            reverse("article-add"),
            {
                "title": "New published article",
                "sutian": "",
                "text": "Article text",
                "editoria": [editorial.pk],
                "creators": [creator.pk],
                "concept_to_add": "",
                "concepts": [],
                "ai_concepts": [],
                "publish": "",
            },
        )

        article = Artigo.objects.get(title="New published article")
        self.assertRedirects(response, reverse("article-search"))
        self.assertEqual(Publicado.objects.filter(artigo=article).count(), 1)

    def test_article_create_publication_displays_related_articles(self):
        related_article = Artigo.objects.create(
            title="Related published article",
            text="Related article text",
        )
        concept = Recurso.objects.get(
            uri=str(Annotator.get_reifications(load_ontology())[0])
        )
        self.attach_concept(related_article, concept)
        related_publication = Publicado.objects.create(
            artigo=related_article,
            html="",
            rdf_annotation="",
        )
        editorial = Editoria.objects.create(topico="Health")
        creator = Creator.objects.create(
            name="Reporter",
            email="https://example.test/reporter",
        )

        response = self.client.post(
            reverse("article-add"),
            {
                "title": "New published article",
                "sutian": "",
                "text": "Article text",
                "editoria": [editorial.pk],
                "creators": [creator.pk],
                "concept_to_add": "",
                "concepts": [concept.pk],
                "ai_concepts": [],
                "publish": "",
            },
        )

        article = Artigo.objects.get(title="New published article")
        publication = Publicado.objects.get(artigo=article)
        published_response = self.client.get(
            reverse("article-publish", args=[publication.pk])
        )

        self.assertRedirects(response, reverse("article-search"))
        self.assertContains(published_response, "Continue lendo")
        self.assertContains(published_response, related_article.title)
        self.assertContains(
            published_response,
            related_publication.get_absolute_url(),
        )

    def test_adding_concept_updates_edit_list_and_returns_to_section(self):
        article = Artigo.objects.create(title="Article", text="Article text")
        editorial = Editoria.objects.create(topico="Health")
        creator = Creator.objects.create(
            name="Reporter",
            email="https://example.test/reporter",
        )
        existing_concept = Recurso.objects.create(
            namespace=Namespace.objects.first(),
            uri="<Class *https://example.test/existing*>",
            valor="Existing",
        )
        new_concept = Recurso.objects.create(
            namespace=Namespace.objects.first(),
            uri="<Class *https://example.test/new*>",
            valor="New concept",
        )
        article.editoria.add(editorial)
        article.creators.add(creator)
        article.save(concepts=[existing_concept.pk])

        response = self.client.post(
            reverse("article-edit", args=[article.pk]),
            {
                "title": article.title,
                "sutian": "",
                "text": article.text,
                "editoria": [editorial.pk],
                "creators": [creator.pk],
                "concept_to_add": new_concept.pk,
                "concepts": [existing_concept.pk],
                "add_concept": "",
            },
            follow=True,
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.redirect_chain,
            [(article.get_absolute_url() + "#concepts-heading", 302)],
        )
        self.assertSetEqual(
            set(
                response.context["related_concepts"].values_list("pk", flat=True)
            ),
            {existing_concept.pk, new_concept.pk},
        )
        self.assertContains(response, "2 conceitos associados")

    def test_add_concept_without_selection_does_not_add_a_concept(self):
        article = Artigo.objects.create(title="Article", text="Article text")
        editorial = Editoria.objects.create(topico="Health")
        creator = Creator.objects.create(
            name="Reporter",
            email="https://example.test/reporter",
        )
        article.editoria.add(editorial)
        article.creators.add(creator)
        existing_concept = Recurso.objects.create(
            namespace=Namespace.objects.first(),
            uri="<Class *https://example.test/existing*>",
            valor="Existing",
        )
        new_concept = Recurso.objects.create(
            namespace=Namespace.objects.first(),
            uri="<Class *https://example.test/new*>",
            valor="New concept",
        )
        property_resource = Recurso.objects.create(
            namespace=Namespace.objects.first(),
            uri="<Property *https://example.test/property*>",
            valor="Property",
        )
        article.save(concepts=[existing_concept.pk])

        response = self.client.get(reverse("article-edit", args=[article.pk]))
        choices = response.context["form"].fields["concept_to_add"].queryset
        self.assertIn(new_concept, choices)
        self.assertNotIn(existing_concept, choices)
        self.assertNotIn(property_resource, choices)
        self.assertEqual(
            response.context["form"].fields["concept_to_add"].empty_label,
            "Selecione um conceito",
        )
        self.assertContains(response, "Selecione um conceito")

        response = self.client.post(
            reverse("article-edit", args=[article.pk]),
            {
                "title": article.title,
                "sutian": "",
                "text": article.text,
                "editoria": [editorial.pk],
                "creators": [creator.pk],
                "concept_to_add": "",
                "concepts": [existing_concept.pk],
                "add_concept": "",
            },
        )

        self.assertEqual(response.status_code, 302)
        self.assertFalse(
            Tripla.objects.filter(
                artigo=article,
                objeto__in=[new_concept, property_resource],
            ).exists()
        )
        self.assertTrue(
            Tripla.objects.filter(
                artigo=article,
                objeto=existing_concept,
            ).exists()
        )

    def test_adding_concept_while_creating_article_redirects_to_section(self):
        editorial = Editoria.objects.create(topico="Health")
        creator = Creator.objects.create(
            name="Reporter",
            email="https://example.test/reporter",
        )
        concept = Recurso.objects.create(
            namespace=Namespace.objects.first(),
            uri="<Class *https://example.test/new*>",
            valor="New concept",
        )

        response = self.client.post(
            reverse("article-add"),
            {
                "title": "New article",
                "sutian": "",
                "text": "Article text",
                "editoria": [editorial.pk],
                "creators": [creator.pk],
                "concept_to_add": concept.pk,
                "concepts": [],
                "add_concept": "",
            },
            follow=True,
        )

        article = Artigo.objects.get(title="New article")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.redirect_chain,
            [(article.get_absolute_url() + "#concepts-heading", 302)],
        )
        self.assertTrue(
            Tripla.objects.filter(artigo=article, objeto=concept).exists()
        )
        self.assertContains(response, "1 conceito associado")

    def test_all_project_html_templates_compile(self):
        for template_name in (
            "cms/index.html",
            "cms/article_form.html",
            "cms/artigo_list.html",
            "cms/artigo_publish_search.html",
            "cms/menu.html",
            "cms/only_render.html",
            "cms/published.html",
            "cms/published_data.html",
            "cms/post_comfirm_delete.html",
            "kms/kms.html",
        ):
            with self.subTest(template=template_name):
                self.assertIsNotNone(get_template(template_name))

    def test_kms_uses_project_ontology_path(self):
        response = self.client.get("/kms/")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["dados"])

    def test_missing_publication_rdf_returns_404(self):
        response = self.client.get(reverse("article-rdf", args=[999999]))
        self.assertEqual(response.status_code, 404)

    def test_published_concept_links_open_the_publication_rdf(self):
        article = Artigo.objects.create(title="Article", text="Text")
        concept = Recurso.objects.create(
            namespace=Namespace.objects.first(),
            uri="<Class *https://example.test/concept*>",
            valor="Concept",
        )
        self.attach_concept(article, concept)
        html = render_to_string(
            "cms/published.html",
            {
                "related_concepts": [concept],
                "related_articles": [],
                "editor": [],
                "autors": [],
            },
        )
        publication = article.publish(html=html)

        response = self.client.get(
            reverse("article-publish", args=[publication.pk])
        )

        rdf_url = reverse("article-rdf", args=[publication.pk])
        self.assertContains(response, f'href="{rdf_url}"')
        rdf_response = self.client.get(rdf_url)
        self.assertEqual(rdf_response.status_code, 200)
        self.assertEqual(rdf_response["Content-Type"], "application/rdf+xml")
        self.assertContains(rdf_response, "https://example.test/concept")
        self.assertNotContains(response, "href=&lt;Class")

    def test_existing_publications_repair_legacy_concept_links(self):
        article = Artigo.objects.create(title="Article", text="Text")
        publication = Publicado.objects.create(
            artigo=article,
            html=(
                '<a href=&lt;Class *https://example.test/concept*&gt;>'
                "Concept</a>"
            ),
            rdf_annotation="",
        )
        concept = Recurso.objects.create(
            namespace=Namespace.objects.first(),
            uri="<Class *https://example.test/concept*>",
            valor="Concept",
        )
        self.attach_concept(article, concept)

        response = self.client.get(
            reverse("article-publish", args=[publication.pk])
        )

        self.assertContains(
            response,
            f'href="{reverse("article-rdf", args=[publication.pk])}"',
        )
        self.assertNotContains(response, "href=&lt;Class")

    def test_article_delete_uses_existing_confirmation_template(self):
        article = Artigo.objects.create(title="Delete me", text="Text")
        response = self.client.get(reverse("article-delete", args=[article.pk]))
        self.assertEqual(response.status_code, 200)

    def test_article_list_shows_draft_and_published_statuses(self):
        draft = Artigo.objects.create(title="Draft", text="Draft text")
        published = Artigo.objects.create(title="Published", text="Published text")
        Publicado.objects.create(
            artigo=published,
            html="<p>Published article</p>",
            rdf_annotation="",
        )

        response = self.client.get(reverse("article-list"))

        self.assertEqual(response.status_code, 200)
        publication_statuses = {
            article.pk: article.has_publication
            for article in response.context["object_list"]
        }
        self.assertFalse(publication_statuses[draft.pk])
        self.assertTrue(publication_statuses[published.pk])
        self.assertContains(
            response,
            'class="article-status article-status-draft" aria-label="Status: rascunho">Rascunho</span>',
        )
        self.assertContains(
            response,
            'class="article-status article-status-published" aria-label="Status: publicado">Publicado</span>',
        )

    def test_article_list_can_filter_to_drafts_only(self):
        draft = Artigo.objects.create(title="Draft only", text="Draft text")
        published = Artigo.objects.create(title="Published only", text="Published text")
        Publicado.objects.create(
            artigo=published,
            html="<p>Published article</p>",
            rdf_annotation="",
        )

        response = self.client.get(reverse("article-list"), {"drafts": "1"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            list(response.context["object_list"].values_list("pk", flat=True)),
            [draft.pk],
        )
        self.assertContains(response, "Somente rascunhos")
        self.assertContains(
            response,
            'name="drafts" value="1" checked',
        )

    def test_article_update_saves_selected_many_to_many_values(self):
        article = Artigo.objects.create(title="Before", text="Text")
        creator = Creator.objects.create(
            name="Reporter",
            email="https://example.test/reporter",
        )
        editorial = Editoria.objects.create(topico="Health")
        concept = Recurso.objects.create(
            namespace=Namespace.objects.first(),
            uri="<Class *https://example.test/concept*>",
            valor="Concept",
        )

        response = self.client.post(
            reverse("article-edit", args=[article.pk]),
            {
                "title": "After",
                "sutian": "",
                "text": "Updated text",
                "editoria": [editorial.pk],
                "creators": [creator.pk],
                "concept_to_add": concept.pk,
                "concepts": [],
            },
        )

        self.assertEqual(response.status_code, 302)
        article.refresh_from_db()
        self.assertEqual(list(article.editoria.all()), [editorial])
        self.assertEqual(list(article.creators.all()), [creator])

    def test_related_article_ranking_uses_batched_resource_queries(self):
        ontology_leaves = Annotator.get_reifications(load_ontology())
        ontology_leaf, sibling_leaf = next(
            (left, right)
            for index, left in enumerate(ontology_leaves)
            for right in ontology_leaves[index + 1:]
            if set(left.parents()) & set(right.parents())
        )
        concept = Recurso.objects.get(uri=str(ontology_leaf))
        sibling_concept = Recurso.objects.filter(uri=str(sibling_leaf)).first()
        if sibling_concept is None:
            sibling_concept = Recurso.objects.create(
                namespace=Namespace.objects.first(),
                uri=str(sibling_leaf),
                valor=Annotator.zika_ontology_uri_to_text(sibling_leaf),
            )
        predicate = Recurso.objects.get(uri="<Property *http://purl.org/ao/hasTopic*>")
        article = Artigo.objects.create(title="Current", text="Text")
        related_article = Artigo.objects.create(title="Related", text="Text")
        sibling_article = Artigo.objects.create(title="Sibling", text="Text")
        for candidate in (article, related_article, sibling_article):
            Publicado.objects.create(
                artigo=candidate,
                html="<p>Published</p>",
                rdf_annotation="",
            )
        for candidate, resource in (
            (article, concept),
            (related_article, concept),
            (sibling_article, sibling_concept),
        ):
            Tripla.objects.create(
                artigo=candidate,
                predicado=predicate,
                objeto=resource,
            )

        view = ArticleUpdateView()
        view.object = article
        view.kwargs = {"pk": article.pk}
        with self.assertNumQueries(3):
            related_articles = view.get_related_articles()

        self.assertEqual(related_articles, [related_article, sibling_article])
        self.assertEqual(related_articles[0].shared_concept_count, 1)
        self.assertEqual(related_articles[1].shared_concept_count, 0)
