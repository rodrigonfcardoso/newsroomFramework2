from django.forms import ModelForm
from django import forms
from cms.models import Artigo, Recurso, Tripla

class ResourceChoiceField(forms.ModelChoiceField):

    def label_from_instance(self, obj):
        return '{valor} {uri}'.format(valor=obj.valor, uri=obj.uri)
        

class ArticleForm(ModelForm):

    concept_to_add = ResourceChoiceField(
        queryset=Recurso.objects.none(),
        empty_label="Selecione um conceito",
        required=False,
    )

    class Meta:
        model = Artigo
        fields = ['title', 'sutian', 'text','editoria', 'creators']
        labels = {'title':'','sutian':'','creators': 'Autores','text': ''}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        concepts = Recurso.objects.filter(uri__startswith="<Class *")
        if self.instance.pk:
            existing_concepts = Tripla.objects.filter(
                artigo=self.instance
            ).values_list("objeto_id", flat=True)
            concepts = concepts.exclude(pk__in=existing_concepts)
        self.fields["concept_to_add"].queryset = concepts
        self.fields['concept_to_add'].label = "Conceitos à adicionar"
        self.fields['title'].widget.attrs.update({'class' : 'title','placeholder' : 'Titulo'})
        self.fields['sutian'].widget.attrs.update({'class' : 'sutian','placeholder' : 'Sutian'})
        self.fields['creators'].widget.attrs.update({'class' : 'creators'})
        self.fields['text'].widget.attrs.update({'class' : 'text','placeholder' : 'Texto'})
        self.fields['editoria'].widget.attrs.update({'class' : 'editoria','placeholder' : 'Texto'})
        self.fields['concept_to_add'].widget.attrs.update({'class' : 'concept_to_add'})

    def clean_concept_to_add(self):
        concept = self.cleaned_data["concept_to_add"]
        return concept

class ArticleSearchForm(forms.Form):

    titulo = forms.CharField(label='Título', max_length=100)
    
    class Meta:
        model = Artigo
        fields = []



