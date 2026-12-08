from django.contrib import admin
from .models import AIConceptEvidence, Creator, Editoria, Artigo

#def keySuggest(modeladmin, request, queryset):


class ArtigoAdmin(admin.ModelAdmin):
    list_filter = ( )
    #actions = [keySuggest]


class AIConceptEvidenceAdmin(admin.ModelAdmin):
    list_display = (
        "article",
        "concept_label",
        "short_mention",
        "suggested_uri",
        "accepted",
        "mention_is_verbatim",
        "created_at",
    )
    list_filter = ("accepted", "mention_is_verbatim", "created_at")
    search_fields = ("article__title", "concept_label", "mention", "suggested_uri")
    readonly_fields = ("analysis_id", "created_at")

    @admin.display(description="Trecho")
    def short_mention(self, evidence):
        return evidence.mention[:80]


# Register your models here.

admin.site.register(Artigo, ArtigoAdmin)
admin.site.register(Creator)
admin.site.register(Editoria)
admin.site.register(AIConceptEvidence, AIConceptEvidenceAdmin)
