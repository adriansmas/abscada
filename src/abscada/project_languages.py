"""Project text translations. Identifiers, bindings and process values stay untouched."""
from __future__ import annotations

import copy
import csv
import io
import re
from dataclasses import dataclass
from .i18n import tr
from .table_text import protect, unprotect

TEXT_KEYS = {'text', 'title', 'message', 'default_text', 'disabled_reason', 'tooltip', 'description'}


# Offered in the pickers; any other ISO code can still be typed.
KNOWN = {'es': 'Español', 'en': 'English', 'ca': 'Català', 'eu': 'Euskara', 'gl': 'Galego', 'fr': 'Français',
         'de': 'Deutsch', 'it': 'Italiano', 'pt': 'Português', 'nl': 'Nederlands', 'pl': 'Polski', 'ro': 'Română',
         'sv': 'Svenska', 'da': 'Dansk', 'fi': 'Suomi', 'cs': 'Čeština', 'tr': 'Türkçe', 'ru': 'Русский',
         'zh': '中文', 'ja': '日本語', 'ar': 'العربية'}


def language_name(code):
    return KNOWN.get(code, code)


def set_languages(project, codes, default):
    """Declare the project's languages. Translations into a dropped language are removed with it."""
    codes = list(dict.fromkeys(codes))
    for entry in entries(project):
        value = entry.value
        if isinstance(value, dict):
            entry.owner[entry.key] = {code: text for code, text in value.items() if code in codes}
    project.manifest['languages'] = codes
    project.manifest['default_language'] = default


def languages(project):
    return project.manifest.get('languages', ['es'])


def default_language(project):
    return project.manifest.get('default_language', languages(project)[0])


def is_text(value):
    return isinstance(value, str) or (isinstance(value, dict) and bool(value)
        and all(isinstance(k, str) and isinstance(v, str) for k, v in value.items()))


def resolve(value, language, default='es'):
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        return value.get(language) or value.get(default) or ''
    return ''


def edited(value, text, language, default='es'):
    if isinstance(value, str) and language == default:
        return text
    result = dict(value) if isinstance(value, dict) else {default: value}
    result[language] = text
    return result


def localized(document, language, default='es', *, category=False):
    if isinstance(document, list):
        return [localized(v, language, default, category=category) for v in document]
    if not isinstance(document, dict):
        return document
    return {k: resolve(v, language, default) if k in TEXT_KEYS or (category and k == 'name')
            else localized(v, language, default) for k, v in document.items()}


@dataclass
class TextEntry:
    path: str
    owner: dict
    key: str

    @property
    def value(self):
        return self.owner[self.key]


def entries(project, only=None):
    def walk(value, path, category=False):
        if isinstance(value, dict):
            for key, child in value.items():
                pointer = path + '/' + key.replace('~', '~0').replace('/', '~1')
                if key in TEXT_KEYS or (category and key == 'name'):
                    yield TextEntry(pointer, value, key)
                else:
                    yield from walk(child, pointer, category=key == 'categories')
        elif isinstance(value, list):
            for index, child in enumerate(value):
                identity = str(index)
                if isinstance(child, dict):
                    if isinstance(child.get('id'), str):
                        identity = '@' + child['id']
                    elif 'text' in child and isinstance(child.get('value'), str):
                        identity = '=' + child['value']
                identity = identity.replace('~', '~0').replace('/', '~1')
                yield from walk(child, path + '/' + identity, category)
    if only:
        # One document: («screens», name).
        kind, name = only
        yield from walk(getattr(project, kind)[name], kind + '/' + name.replace('~', '~0').replace('/', '~1'))
        return
    for key in ('screens', 'faceplates', 'alarms', 'trends', 'alarm_views'):
        yield from walk(getattr(project, key), key)


def validate(project, only=None):
    validate_codes(project)
    codes, default = languages(project), default_language(project)
    for entry in entries(project, only):
        value = entry.value
        if not is_text(value):
            raise ValueError(tr('{path}: texto o traducciones inválidos', path=entry.path))
        if isinstance(value, dict) and (set(value) - set(codes) or default not in value):
            raise ValueError(tr('{path}: traducciones sin idioma por defecto o con idioma no declarado', path=entry.path))


def validate_codes(project):
    """The declared languages only (the texts are checked by ``validate``)."""
    codes = languages(project)
    if (not isinstance(codes, list) or not codes
            or any(not isinstance(c, str) or not re.fullmatch(r'[a-z]{2,3}(?:-[A-Za-z0-9]{2,8})*', c) for c in codes)
            or len(codes) != len(set(codes))):
        raise ValueError(tr('Idiomas de proyecto inválidos'))
    default = default_language(project)
    if default not in codes:
        raise ValueError(tr('El idioma por defecto debe pertenecer a los idiomas del proyecto'))
    if project.manifest.get('initial_language', 'project') not in {'project', 'station', 'user'}:
        raise ValueError(tr('Origen del idioma inicial inválido'))


def missing(project):
    for entry in entries(project):
        value = entry.value
        for code in languages(project):
            text = value.get(code, '') if isinstance(value, dict) else value if code == default_language(project) else ''
            if not text.strip() and resolve(value, default_language(project)).strip():
                yield tr('{path}: falta traducción {code}', path=entry.path, code=code)


def resolved_project(project, language, only=None):
    """The project with its texts in ``language``. Only the translated collections are new;
    the rest is shared with ``project`` (read it, do not change it). With ``only`` (a screen)
    the other screens keep their stored texts."""
    result = copy.copy(project)
    default = default_language(project)
    if only:
        result.screens = dict(project.screens)
        result.screens[only] = localized(project.screens[only], language, default)
        result.faceplates = localized(project.faceplates, language, default)
        return result
    for key in ('screens', 'faceplates', 'trends', 'alarm_views'):
        setattr(result, key, localized(getattr(project, key), language, default))
    result.alarms = localized(project.alarms, language, default)
    result.alarms['categories'] = localized(project.alarms['categories'], language, default, category=True)
    return result


def export_csv(project):
    output = io.StringIO(newline='')
    writer = csv.writer(output)
    writer.writerow(['path', *languages(project)])
    for entry in entries(project):
        value = entry.value
        writer.writerow([entry.path, *[protect(value.get(c, '') if isinstance(value, dict)
            else value if c == default_language(project) else '') for c in languages(project)]])
    return output.getvalue()


def import_csv(project, content):
    """Validate the whole import before changing anything; paths identify source fields."""
    reader = csv.DictReader(io.StringIO(content.lstrip('\ufeff')))
    if reader.fieldnames != ['path', *languages(project)]:
        raise ValueError(tr('Las columnas deben ser path y los idiomas del proyecto'))
    available = {e.path: e for e in entries(project)}
    updates, seen = [], set()
    for row in reader:
        path = row['path']
        if path not in available or path in seen or None in row or any(v is None for v in row.values()):
            raise ValueError(tr('Fila de traducción inválida: {path}', path=path))
        seen.add(path)
        row = {column: value if column == 'path' else unprotect(value) for column, value in row.items()}
        entry = available[path]
        if path.startswith('faceplates/'):
            from .faceplate_libraries import owner
            template = path.split('/')[1].replace('~1', '/').replace('~0', '~')
            if owner(project, template):
                expected = {c: entry.value.get(c, '') if isinstance(entry.value, dict)
                    else entry.value if c == default_language(project) else '' for c in languages(project)}
                if any(row[c] != expected[c] for c in languages(project)):
                    raise ValueError(tr('{path}: librería de solo lectura; traduce la biblioteca en su proyecto de origen', path=path))
                continue
        updates.append((entry, {c: row[c] for c in languages(project)}))
    for entry, value in updates:
        entry.owner[entry.key] = value
