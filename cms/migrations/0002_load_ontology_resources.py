import os

from django.conf import settings
from django.db import migrations


def load_ontology_resources(apps, schema_editor):
    from ontospy import Ontospy

    Namespace = apps.get_model("cms", "Namespace")
    Recurso = apps.get_model("cms", "Recurso")
    database = schema_editor.connection.alias
    ontology_dir = os.path.join(settings.BASE_DIR, "newsroomFramework")

    ontologies = (
        ("root-ontology.owl", "classes"),
        ("annotation-core.owl", "properties"),
    )

    for filename, entity_type in ontologies:
        path = os.path.join(ontology_dir, filename)
        with open(path, encoding="utf-8") as ontology_file:
            rdf_content = ontology_file.read()

        ontology = Ontospy(path, verbose=False)
        namespace_uri = str(ontology.namespaces[0][1]).partition(")")[0]
        namespace = (
            Namespace.objects.using(database).filter(ns_ref=namespace_uri).first()
        )
        if namespace is None:
            namespace = Namespace.objects.using(database).create(
                ns_ref=namespace_uri,
                rdf=rdf_content,
            )

        entities = (
            ontology.all_classes if entity_type == "classes"
            else ontology.all_properties
        )
        existing_uris = set(
            Recurso.objects.using(database)
            .filter(namespace_id=namespace.pk)
            .values_list("uri", flat=True)
        )
        resources = []
        for entity in entities:
            uri = str(entity)
            if uri in existing_uris:
                continue

            if entity_type == "classes":
                label = uri.partition("#")[-1].partition("*")[0].replace("_", " ")
            else:
                label = uri.rsplit("/", 1)[-1].partition("*")[0]
            resources.append(
                Recurso(namespace_id=namespace.pk, uri=uri, valor=label)
            )

        Recurso.objects.using(database).bulk_create(resources, batch_size=500)


class Migration(migrations.Migration):
    dependencies = [("cms", "0001_initial")]

    operations = [
        migrations.RunPython(load_ontology_resources, migrations.RunPython.noop),
    ]
