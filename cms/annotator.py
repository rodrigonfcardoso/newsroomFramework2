from datetime import datetime
from functools import lru_cache
from html import unescape
import os
import re

from rdflib import BNode, Graph, Literal, URIRef, XSD
from rdflib.namespace import Namespace, RDF

from newsroomFramework.settings import PROJECT_ROOT


@lru_cache(maxsize=1)
def load_ontology():
    from ontospy import Ontospy

    ontology_path = os.path.join(PROJECT_ROOT, "root-ontology.owl")
    return Ontospy(ontology_path, verbose=False)


class Annotator:

    @staticmethod
    def get_text_sentences(text):
        text = unescape(re.sub(r"<[^>]*>", " ", text))
        sentences = re.split(r"(?<=[.!?])\s+|\n+", text)
        return [
            re.findall(r"[^\W_]+(?:['’][^\W_]+)*", sentence, flags=re.UNICODE)
            for sentence in sentences
            if sentence.strip()
        ]

    @staticmethod
    def get_article_concepts(concept_text_list, text):
        sentences = Annotator.get_text_sentences(text)
        concepts_by_first_token = {}
        for concept in concept_text_list:
            tokens = Annotator.get_text_sentences(concept)
            original = tuple(token for sentence in tokens for token in sentence)
            normalized = tuple(token.casefold() for token in original)
            if normalized:
                concepts_by_first_token.setdefault(normalized[0], []).append(
                    (normalized, original)
                )

        found = set()
        concepts_found = []
        for sentence in sentences:
            normalized_sentence = [token.casefold() for token in sentence]
            for start, first_token in enumerate(normalized_sentence):
                for normalized, original in concepts_by_first_token.get(first_token, ()):
                    end = start + len(normalized)
                    if tuple(normalized_sentence[start:end]) == normalized and normalized not in found:
                        found.add(normalized)
                        concepts_found.append(list(original))

        return concepts_found

    @staticmethod
    def get_reifications(onto):
        return [entity for entity in onto.all_classes if not entity.children()]

    @staticmethod
    def add_related_concepts(parents, elem_set):
        for entity in parents:
            if entity not in elem_set:
                elem_set.add(entity)
                Annotator.add_related_concepts(entity.parents(), elem_set)

    @staticmethod
    def get_number_of_brothers(set_a, set_b, onto_nodes):
        onto_nodes_list_set_a = [onto_nodes[uri] for uri in set_a if uri in onto_nodes]
        onto_nodes_list_set_b = [onto_nodes[uri] for uri in set_b if uri in onto_nodes]
        b_parents_set = {parent for entity in onto_nodes_list_set_b for parent in entity.parents()}
        brother_count = 0
        for entity in onto_nodes_list_set_a:
            p = set(entity.parents())
            if p.issubset(b_parents_set):
                brother_count += 1
        return brother_count

    @staticmethod
    def update_graph(basefile, doc_ref, annotations_concepts_uris, author, graph=None):
        AO = Namespace("http://purl.org/ao/core/")
        PAV = Namespace("http://cdn.rawgit.com/pav-ontology/pav/2.0/pav.owl")
        AOF = Namespace("http://purl.org/ao/foaf/")

        graph = Graph() if graph is None else graph
        if basefile and os.path.isfile(basefile):
            graph.parse(source=basefile, format="xml")
        elif not len(graph):
            graph.bind("aof", AOF)
            graph.bind("ao", AO)
            graph.bind("pav", PAV)

        for concept_uri in annotations_concepts_uris:
            annotation = BNode()
            graph.add((annotation, RDF.type, AO.Annotation))
            graph.add((annotation, AOF.annotatesDocument, URIRef(str(doc_ref))))
            graph.add((annotation, AO.hasTopic, URIRef(str(concept_uri))))
            graph.add((annotation, PAV.createdOn, Literal(datetime.now().date(), datatype=XSD.date)))
            for author_name in author:
                graph.add((annotation, PAV.createdB, Literal(author_name)))

        return graph

    @staticmethod
    def uri_to_text(uri_to_text_func, concepts):
        return {uri_to_text_func(concept): concept for concept in concepts}

    @staticmethod
    def zika_ontology_uri_to_text(uri):
        return str(uri).partition('#')[-1].partition('*')[0].replace('_',' ')
