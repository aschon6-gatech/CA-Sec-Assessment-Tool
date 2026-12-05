from pathlib import Path

from django import template
from django.contrib.staticfiles import finders
from django.templatetags.static import static


register = template.Library()


@register.simple_tag
def versioned_static(path):
    url = static(path)
    filename = finders.find(path)
    if filename is None:
        return url
    try:
        version = Path(filename).stat().st_mtime_ns
    except OSError:
        return url
    separator = "&" if "?" in url else "?"
    return f"{url}{separator}v={version}"
