from rdflib import Graph

from django.test import TestCase
from django.template.loader import get_template, render_to_string
from django.urls import reverse

from cms.annotator import Annotator, load_ontology
from cms.make_set import SearchSyntaxError, parse_search_expression
from cms.models import Artigo, Creator, Editoria, Namespace, Publicado, Recurso, Tripla
from cms.views import ArticleUpdateView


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

    def test_article_annotation_loads_ontology_from_project_path(self):
        leaf = Annotator.get_reifications(load_ontology())[0]
        concept_name = Annotator.zika_ontology_uri_to_text(leaf)
        article = Artigo.objects.create(title="Article", text=concept_name)

        article.annotate()

        self.assertTrue(Tripla.objects.filter(artigo=article).exists())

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
        ontology_leaf = Annotator.get_reifications(load_ontology())[0]
        concept = Recurso.objects.get(uri=str(ontology_leaf))
        predicate = Recurso.objects.get(uri="<Property *http://purl.org/ao/hasTopic*>")
        article = Artigo.objects.create(title="Current", text="Text")
        related_article = Artigo.objects.create(title="Related", text="Text")
        for candidate in (article, related_article):
            Tripla.objects.create(
                artigo=candidate,
                predicado=predicate,
                objeto=concept,
            )
            Publicado.objects.create(
                artigo=candidate,
                html="<p>Published</p>",
                rdf_annotation="",
            )

        view = ArticleUpdateView()
        view.object = article
        view.kwargs = {"pk": article.pk}
        with self.assertNumQueries(3):
            related_articles = view.get_related_articles()

        self.assertEqual(related_articles, [related_article])
