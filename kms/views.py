import os

from django.conf import settings
from django.shortcuts import render
from rdflib import Graph


def kms(request):
    ontology_path = os.path.join(
        settings.BASE_DIR, "kms", "rdf_owl", "zika_virus.rdf"
    )
    graph = Graph().parse(source=ontology_path, format="xml")
    results = graph.query(
        """
        SELECT ?subject ?predicate ?object
        WHERE {
            ?subject ?predicate ?object
        }
        LIMIT 500
        """
    )
    dados = [
        (str(row.subject), str(row.predicate), str(row.object))
        for row in results
    ]
    return render(request, "kms/kms.html", {"dados": dados})
