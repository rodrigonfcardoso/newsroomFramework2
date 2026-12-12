import uuid

from django.db import models
from django.urls import reverse
from django.db import transaction

from ckeditor.fields import RichTextField
from cms.annotator import Annotator, load_ontology

class Creator(models.Model):
    name = models.CharField(max_length=50)
    email = models.URLField()

    def __str__(self):
        return self.name

class Editoria(models.Model):
    topico = models.CharField(max_length=30) #vide iptc media topics

    def __str__(self):
        return self.topico

class Artigo(models.Model):

    title = models.CharField(max_length=150)
    sutian = models.CharField(max_length=150,blank=True)
    text = RichTextField(config_name='default', verbose_name=u'Matéria', default="")
    editoria = models.ManyToManyField(Editoria)
    creators = models.ManyToManyField(Creator)
    a = Annotator()

    def __str__(self):
        return self.title

    def get_absolute_url(self):
        return reverse('article-edit', args=[self.id])

    def get_last_publish(self):
        return Publicado.objects.filter(artigo=self).order_by("-data", "-pk").first()
    
    def get_last_publish_url(self):
        last_publish = self.get_last_publish()
        if last_publish is None:
            raise Publicado.DoesNotExist(
                f"Artigo {self.pk} ainda não possui publicação."
            )
        return last_publish.get_absolute_url()

    @transaction.atomic
    def save(self, *args, **kwargs):
        concepts_list = kwargs.pop("concepts", None)
        super().save(*args, **kwargs)
        if concepts_list is not None and self.pk is not None:
            self.update_annotations_in_db(concepts_list)

    @transaction.atomic
    def update_annotations_in_db(self,concepts_to_annotate_list):
        target_ids = set(
            Recurso.objects.filter(pk__in=concepts_to_annotate_list)
            .values_list("pk", flat=True)
        )
        current_ids = set(
            Tripla.objects.filter(artigo=self)
            .values_list("objeto_id", flat=True)
        )

        Tripla.objects.filter(artigo=self, objeto_id__in=current_ids - target_ids).delete()

        missing_ids = target_ids - current_ids
        if missing_ids:
            predicate = Recurso.objects.get(uri="<Property *http://purl.org/ao/hasTopic*>")
            Tripla.objects.bulk_create(
                Tripla(artigo=self, predicado=predicate, objeto_id=resource_id)
                for resource_id in missing_ids
            )

    def get_matched_concept_ids(self):
        onto = load_ontology()
        concepts_by_label = {}
        for concept in onto.all_classes:
            label = self.a.zika_ontology_uri_to_text(concept)
            label_tokens = tuple(
                token.casefold()
                for sentence in self.a.get_text_sentences(label)
                for token in sentence
            )
            if label_tokens:
                concepts_by_label.setdefault(label_tokens, []).append(concept)

        matched_concepts = [
            concept
            for matched_tokens in self.a.get_article_concepts(
                [" ".join(tokens) for tokens in concepts_by_label],
                self.text,
            )
            for concept in concepts_by_label[
                tuple(token.casefold() for token in matched_tokens)
            ]
        ]
        concepts_to_annotate = set()
        self.a.add_related_concepts(matched_concepts, concepts_to_annotate)
        return set(
            Recurso.objects.filter(
                uri__in=[str(concept) for concept in concepts_to_annotate]
            ).values_list("pk", flat=True)
        )

    def annotate(self, *args, additional_concept_ids=None, **kwargs):
        self.save(*args, **kwargs)
        self.update_annotations_in_db(
            self.get_matched_concept_ids() | set(additional_concept_ids or [])
        )
    
    @transaction.atomic
    def publish(self, *args, **kwargs):
        html = kwargs.pop("html").replace("\n", "").replace("\r", "")
        last_publish = self.get_last_publish()

        graph = None
        if last_publish is not None:
            from rdflib import Graph

            graph = Graph().parse(data=last_publish.rdf_annotation, format="xml")

        concept_uris = [
            uri.split("*")[1] if "*" in uri else uri
            for uri in Recurso.objects.filter(
                pk__in=Tripla.objects.filter(artigo=self).values("objeto_id")
            ).values_list("uri", flat=True)
        ]
        graph = self.a.update_graph(
            None,
            self.get_absolute_url(),
            concept_uris,
            self.creators.values_list("name", flat=True),
            graph=graph,
        )
        return Publicado.objects.create(
            artigo=self,
            html=html,
            rdf_annotation=graph.serialize(format="xml"),
        )

class Publicado(models.Model):
    artigo = models.ForeignKey(Artigo,on_delete=models.CASCADE)
    data = models.DateTimeField(auto_now_add=True)
    html = models.TextField(verbose_name=u'html', max_length=None)
    rdf_annotation = models.TextField(verbose_name=u'rdf_annotation', max_length=None)

    def get_absolute_url(self):
        return reverse('article-publish', args=[self.id])

class Namespace(models.Model):
    ns_ref = models.TextField(verbose_name=u'ref', max_length=None)
    rdf = models.TextField(verbose_name=u'rdf', max_length=None)

class Recurso(models.Model):
    namespace = models.ForeignKey(Namespace,null=True, on_delete=models.SET_NULL)
    uri = RichTextField(verbose_name=u'uri')
    valor = RichTextField(verbose_name=u'valor')

class Tripla(models.Model):
    artigo = models.ForeignKey(Artigo,on_delete=models.CASCADE)
    predicado = models.ForeignKey(Recurso,on_delete=models.CASCADE,related_name='predicado')
    objeto = models.ForeignKey(Recurso,on_delete=models.CASCADE,related_name='objeto')


class AIConceptEvidence(models.Model):
    article = models.ForeignKey(
        Artigo,
        on_delete=models.CASCADE,
        related_name="ai_concept_evidence",
    )
    analysis_id = models.UUIDField(default=uuid.uuid4, db_index=True)
    concept_label = models.CharField(max_length=255)
    mention = models.TextField(blank=True)
    mention_is_verbatim = models.BooleanField(null=True, blank=True)
    resource = models.ForeignKey(
        Recurso,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="ai_concept_evidence",
    )
    suggested_uri = models.TextField(blank=True)
    justification = models.TextField(blank=True)
    accepted = models.BooleanField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("created_at", "pk")

    def __str__(self):
        return f"{self.article_id}: {self.concept_label}"
