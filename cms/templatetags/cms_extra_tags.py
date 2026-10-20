from django import template
from django.template.defaultfilters import stringfilter

register = template.Library()

@register.filter
@stringfilter
def uri_cleaned_url_zika_onto(value): 

    parts = value.split("*", 2)
    if len(parts) == 3:
        return parts[1].strip()
    return value.strip().strip("<>")
