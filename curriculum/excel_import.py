"""
curriculum/excel_import.py

Import des étapes (المراحل), des niveaux (السنوات الدراسية) et des matières
(المواد) depuis un fichier Excel (.xlsx), réservé à l'administrateur.

Le fichier a jusqu'à trois feuilles (chacune facultative) :

  « المراحل »  (ou Stages)   : code | name | order_index | description
  « السنوات »  (ou Levels)   : stage_code | code | name | order_index | description
  « المواد »   (ou Subjects) : level_code | name | description | color | icon | is_active

Les en-têtes peuvent être en arabe, en français ou en anglais (voir HEADERS).
Une étape ou un niveau est retrouvé par son code ; une matière, qui n'a pas
de code, par le couple (niveau, nom). Trouvé : mis à jour ; sinon : créé.
Rien n'est supprimé. Pour une matière, une couleur, une icône ou un état
vide garde la valeur actuelle (à la création : #1B7F5C, book, active).

Export : export_workbook() produit le même fichier, avec les données
actuelles seulement (GET /api/curriculum/export/).

Tout ou rien : toutes les lignes sont vérifiées avant d'écrire ; à la
moindre erreur, rien n'est enregistré et les erreurs sont renvoyées avec
la feuille et le numéro de ligne Excel.
"""

from io import BytesIO
from zipfile import BadZipFile

from django.db import transaction
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils.exceptions import InvalidFileException

import re

from .models import Level, Stage, Subject

MAX_FILE_SIZE = 5 * 1024 * 1024  # 5 Mo
MAX_ROWS = 2000

STAGE_SHEETS = ('المراحل', 'stages', 'stage', 'étapes', 'etapes', 'étape', 'etape')
LEVEL_SHEETS = ('السنوات', 'السنوات الدراسية', 'المستويات', 'levels', 'level', 'niveaux', 'niveau')
SUBJECT_SHEETS = ('المواد', 'subjects', 'subject', 'matières', 'matieres', 'matière', 'matiere')
ALL_SHEETS = STAGE_SHEETS + LEVEL_SHEETS + SUBJECT_SHEETS

# Nom de colonne interne -> en-têtes acceptés (comparés sans casse ni espaces).
HEADERS = {
    'stage_code': ('stage_code', 'رمز المرحلة', 'code étape', 'code etape', 'code_etape', 'stage'),
    'level_code': ('level_code', 'رمز السنة', 'رمز المستوى', 'code niveau', 'code_niveau', 'level'),
    'code': ('code', 'الرمز', 'رمز'),
    'name': ('name', 'الاسم', 'اسم', 'nom', 'اسم المرحلة', 'اسم السنة', 'اسم المادة'),
    'order_index': ('order_index', 'order', 'الترتيب', 'ترتيب', 'ordre'),
    'description': ('description', 'الوصف', 'وصف'),
    'color': ('color', 'اللون', 'لون', 'couleur'),
    'icon': ('icon', 'الأيقونة', 'الايقونة', 'أيقونة', 'icône', 'icone'),
    'is_active': ('is_active', 'active', 'نشط', 'نشطة', 'مفعلة', 'actif', 'active ?'),
}

STAGE_COLUMNS = ['code', 'name', 'order_index', 'description']
LEVEL_COLUMNS = ['stage_code', 'code', 'name', 'order_index', 'description']
SUBJECT_COLUMNS = ['level_code', 'name', 'description', 'color', 'icon', 'is_active']
STAGE_REQUIRED = {'code', 'name'}
LEVEL_REQUIRED = {'stage_code', 'code', 'name'}
SUBJECT_REQUIRED = {'level_code', 'name'}

DEFAULT_SUBJECT_COLOR = '#1B7F5C'
DEFAULT_SUBJECT_ICON = 'book'
COLOR_RE = re.compile(r'^#[0-9A-Fa-f]{6}$')
TRUE_WORDS = {'1', 'true', 'vrai', 'yes', 'oui', 'نعم', 'نشط', 'نشطة', 'x', '✓'}
FALSE_WORDS = {'0', 'false', 'faux', 'no', 'non', 'لا', 'متوقف', 'متوقفة'}

# En-têtes du modèle téléchargeable (arabe, puis nom technique entre parenthèses).
TEMPLATE_HEADERS = {
    'stage_code': 'رمز المرحلة (stage_code)',
    'level_code': 'رمز السنة (level_code)',
    'code': 'الرمز (code)',
    'name': 'الاسم (name)',
    'order_index': 'الترتيب (order_index)',
    'description': 'الوصف (description)',
    'color': 'اللون (color)',
    'icon': 'الأيقونة (icon)',
    'is_active': 'نشطة (is_active)',
}


class ExcelImportError(Exception):
    """Fichier illisible ou mal formé (avant même la lecture des lignes)."""


def _norm(value):
    return ' '.join(str(value or '').split()).strip().lower()


def _header_key(value):
    """'الرمز (code)' -> 'code' ; en-tête inconnu -> None."""
    text = _norm(value)
    if '(' in text and text.endswith(')'):
        inner = text[text.rindex('(') + 1:-1].strip()
        for key, aliases in HEADERS.items():
            if inner in aliases:
                return key
        text = text[:text.rindex('(')].strip()
    for key, aliases in HEADERS.items():
        if text in aliases:
            return key
    return None


def _cell(value):
    if value is None:
        return ''
    if isinstance(value, bool):
        return '1' if value else '0'
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value).strip()


def _find_sheet(workbook, names, position):
    for sheet in workbook.worksheets:
        if _norm(sheet.title) in names:
            return sheet
    # Sans nom reconnu : 1re feuille = étapes, 2e = niveaux, 3e = matières.
    if len(workbook.worksheets) > position and not any(
        _norm(s.title) in ALL_SHEETS for s in workbook.worksheets
    ):
        return workbook.worksheets[position]
    return None


def _read_sheet(sheet, columns, required, errors, label):
    """Lignes non vides de la feuille : [(numéro de ligne Excel, {colonne: valeur})]."""
    rows = sheet.iter_rows(values_only=True)
    header = next(rows, None)
    if header is None:
        return []
    positions = {}
    for index, title in enumerate(header):
        key = _header_key(title)
        if key in columns and key not in positions:
            positions[key] = index
    missing = [c for c in columns if c in required and c not in positions]
    if missing:
        errors.append({'sheet': label, 'row': 1, 'field': ','.join(missing),
                       'message': f"Colonne manquante : {', '.join(missing)}."})
        return []
    out = []
    for number, values in enumerate(rows, start=2):
        row = {key: _cell(values[i]) if i < len(values) else '' for key, i in positions.items()}
        if any(row.values()):
            out.append((number, row))
        if len(out) > MAX_ROWS:
            raise ExcelImportError(f"Trop de lignes dans « {label} » (maximum {MAX_ROWS}).")
    return out


def _order(row, number, label, errors, default):
    value = row.get('order_index', '')
    if value == '':
        return default
    try:
        return int(float(value))
    except ValueError:
        errors.append({'sheet': label, 'row': number, 'field': 'order_index',
                       'message': "L’ordre doit être un nombre entier."})
        return default


def _check_common(row, number, label, errors, seen):
    ok = True
    for field in ('code', 'name'):
        if not row.get(field):
            errors.append({'sheet': label, 'row': number, 'field': field, 'message': 'Champ obligatoire.'})
            ok = False
    code = row.get('code', '')
    if len(code) > 20:
        errors.append({'sheet': label, 'row': number, 'field': 'code', 'message': 'Le code dépasse 20 caractères.'})
        ok = False
    if len(row.get('name', '')) > 100:
        errors.append({'sheet': label, 'row': number, 'field': 'name', 'message': 'Le nom dépasse 100 caractères.'})
        ok = False
    if code:
        key = code.lower()
        if key in seen:
            errors.append({'sheet': label, 'row': number, 'field': 'code',
                           'message': f"Code en double dans le fichier (ligne {seen[key]})."})
            ok = False
        else:
            seen[key] = number
    return ok


def _active(row, number, label, errors):
    """'' -> None (garder / défaut) ; oui/non, 1/0, نعم/لا -> bool."""
    value = _norm(row.get('is_active', ''))
    if value == '':
        return None
    if value in TRUE_WORDS:
        return True
    if value in FALSE_WORDS:
        return False
    errors.append({'sheet': label, 'row': number, 'field': 'is_active',
                   'message': "État invalide : mettez 1 / 0 (ou oui / non)."})
    return None


def import_curriculum(file, dry_run=False):
    """
    Lit le fichier et crée / met à jour les étapes, les niveaux et les matières.

    Retourne {"dry_run", "ok", "stages", "levels", "subjects", "errors"}.
    Avec dry_run=True ou en cas d'erreur, rien n'est enregistré.
    """
    if getattr(file, 'size', 0) > MAX_FILE_SIZE:
        raise ExcelImportError('Fichier trop volumineux (maximum 5 Mo).')
    name = (getattr(file, 'name', '') or '').lower()
    if name and not name.endswith(('.xlsx', '.xlsm')):
        raise ExcelImportError('Format non pris en charge : envoyez un fichier Excel .xlsx.')
    try:
        workbook = load_workbook(file, read_only=True, data_only=True)
    except (InvalidFileException, BadZipFile, KeyError, OSError, ValueError) as exc:
        raise ExcelImportError('Fichier Excel illisible.') from exc

    stage_sheet = _find_sheet(workbook, STAGE_SHEETS, 0)
    level_sheet = _find_sheet(workbook, LEVEL_SHEETS, 1)
    subject_sheet = _find_sheet(workbook, SUBJECT_SHEETS, 2)
    if stage_sheet is None and level_sheet is None and subject_sheet is None:
        raise ExcelImportError('Aucune feuille « المراحل », « السنوات » ou « المواد » dans le fichier.')

    errors = []
    stage_label = stage_sheet.title if stage_sheet is not None else 'المراحل'
    level_label = level_sheet.title if level_sheet is not None else 'السنوات'
    subject_label = subject_sheet.title if subject_sheet is not None else 'المواد'
    stage_rows = (_read_sheet(stage_sheet, STAGE_COLUMNS, STAGE_REQUIRED, errors, stage_label)
                  if stage_sheet is not None else [])
    level_rows = (_read_sheet(level_sheet, LEVEL_COLUMNS, LEVEL_REQUIRED, errors, level_label)
                  if level_sheet is not None else [])
    subject_rows = (_read_sheet(subject_sheet, SUBJECT_COLUMNS, SUBJECT_REQUIRED, errors, subject_label)
                    if subject_sheet is not None else [])
    workbook.close()

    existing_stages = {s.code.lower(): s for s in Stage.objects.all()}
    existing_levels = {lv.code.lower(): lv for lv in Level.objects.select_related('stage')}
    existing_subjects = {(sub.level.code.lower(), sub.name): sub for sub in Subject.objects.select_related('level')}

    # 1. Étapes
    stage_plan, seen = [], {}
    for position, (number, row) in enumerate(stage_rows, start=1):
        if _check_common(row, number, stage_label, errors, seen):
            order = _order(row, number, stage_label, errors, position)
            stage_plan.append((number, row, order))
    file_stage_codes = {row['code'].lower() for _n, row, _o in stage_plan}

    # 2. Niveaux : l'étape doit être dans le fichier ou déjà en base.
    level_plan, seen, per_stage = [], {}, {}
    for number, row in level_rows:
        ok = _check_common(row, number, level_label, errors, seen)
        stage_code = row.get('stage_code', '').lower()
        if not stage_code:
            errors.append({'sheet': level_label, 'row': number, 'field': 'stage_code', 'message': 'Champ obligatoire.'})
            ok = False
        elif stage_code not in file_stage_codes and stage_code not in existing_stages:
            errors.append({'sheet': level_label, 'row': number, 'field': 'stage_code',
                           'message': f"Étape inconnue : « {row['stage_code']} »."})
            ok = False
        per_stage[stage_code] = per_stage.get(stage_code, 0) + 1
        if ok:
            order = _order(row, number, level_label, errors, per_stage[stage_code])
            level_plan.append((number, row, order))
    file_level_codes = {row['code'].lower() for _n, row, _o in level_plan}

    # 3. Matières : le niveau doit être dans le fichier ou déjà en base ;
    #    une matière est unique par (niveau, nom).
    subject_plan, seen = [], {}
    for number, row in subject_rows:
        ok = True
        level_code = row.get('level_code', '').lower()
        subject_name = row.get('name', '')
        for field in ('level_code', 'name'):
            if not row.get(field):
                errors.append({'sheet': subject_label, 'row': number, 'field': field, 'message': 'Champ obligatoire.'})
                ok = False
        if level_code and level_code not in file_level_codes and level_code not in existing_levels:
            errors.append({'sheet': subject_label, 'row': number, 'field': 'level_code',
                           'message': f"Niveau inconnu : « {row['level_code']} »."})
            ok = False
        if len(subject_name) > 100:
            errors.append({'sheet': subject_label, 'row': number, 'field': 'name',
                           'message': 'Le nom dépasse 100 caractères.'})
            ok = False
        color = row.get('color', '')
        if color and not color.startswith('#'):
            color = f'#{color}'
        if color and not COLOR_RE.match(color):
            errors.append({'sheet': subject_label, 'row': number, 'field': 'color',
                           'message': 'Couleur invalide : format #RRGGBB (ex. #1B7F5C).'})
            ok = False
        if len(row.get('icon', '')) > 50:
            errors.append({'sheet': subject_label, 'row': number, 'field': 'icon',
                           'message': "L'icône dépasse 50 caractères."})
            ok = False
        before = len(errors)
        active = _active(row, number, subject_label, errors)
        ok = ok and len(errors) == before
        if level_code and subject_name:
            key = (level_code, subject_name)
            if key in seen:
                errors.append({'sheet': subject_label, 'row': number, 'field': 'name',
                               'message': f"Matière en double pour ce niveau (ligne {seen[key]})."})
                ok = False
            else:
                seen[key] = number
        if ok:
            subject_plan.append((number, {**row, 'color': color}, active))

    summary = {
        part: {'created': 0, 'updated': 0, 'unchanged': 0, 'rows': []}
        for part in ('stages', 'levels', 'subjects')
    }

    def record(kind, number, code, name, obj, fields):
        """Compare avec la base : created / updated / unchanged."""
        if obj is None:
            action = 'created'
        elif any(str(getattr(obj, f) or '') != str(v or '') for f, v in fields.items()):
            action = 'updated'
        else:
            action = 'unchanged'
        summary[kind][action] += 1
        summary[kind]['rows'].append({'row': number, 'code': code, 'name': name, 'action': action})
        return action

    for number, row, order in stage_plan:
        fields = {'name': row['name'], 'order_index': order, 'description': row.get('description', '')}
        record('stages', number, row['code'], row['name'], existing_stages.get(row['code'].lower()), fields)
    for number, row, order in level_plan:
        stage = existing_stages.get(row['stage_code'].lower())
        obj = existing_levels.get(row['code'].lower())
        fields = {'name': row['name'], 'order_index': order, 'description': row.get('description', '')}
        action = record('levels', number, row['code'], row['name'], obj, fields)
        if action == 'unchanged' and (stage is None or obj.stage_id != stage.id):
            summary['levels']['unchanged'] -= 1
            summary['levels']['updated'] += 1
            summary['levels']['rows'][-1]['action'] = 'updated'
        summary['levels']['rows'][-1]['stage_code'] = row['stage_code']

    def subject_values(row, active, current):
        """Valeurs à écrire ; une couleur / icône / un état vide garde l'actuel (ou le défaut)."""
        return {
            'description': row.get('description') or None,
            'color': row['color'] or (current.color if current else DEFAULT_SUBJECT_COLOR),
            'icon': row.get('icon') or (current.icon if current else DEFAULT_SUBJECT_ICON),
            'is_active': active if active is not None else (current.is_active if current else True),
        }

    for number, row, active in subject_plan:
        current = existing_subjects.get((row['level_code'].lower(), row['name']))
        record('subjects', number, '', row['name'], current, subject_values(row, active, current))
        summary['subjects']['rows'][-1]['level_code'] = row['level_code']

    result = {'dry_run': dry_run, 'ok': not errors, **summary, 'errors': errors}
    if errors or dry_run:
        return result

    with transaction.atomic():
        stages_by_code = dict(existing_stages)
        levels_by_code = dict(existing_levels)
        for _number, row, order in stage_plan:
            stage = stages_by_code.get(row['code'].lower())
            values = {'name': row['name'], 'order_index': order, 'description': row.get('description') or None}
            if stage is None:
                stage = Stage.objects.create(code=row['code'], **values)
            else:
                for field, value in values.items():
                    setattr(stage, field, value)
                stage.save()
            stages_by_code[row['code'].lower()] = stage
        for _number, row, order in level_plan:
            level = existing_levels.get(row['code'].lower())
            values = {
                'stage': stages_by_code[row['stage_code'].lower()], 'name': row['name'],
                'order_index': order, 'description': row.get('description') or None,
            }
            if level is None:
                level = Level.objects.create(code=row['code'], **values)
            else:
                for field, value in values.items():
                    setattr(level, field, value)
                level.save()
            levels_by_code[row['code'].lower()] = level
        for _number, row, active in subject_plan:
            level = levels_by_code[row['level_code'].lower()]
            current = existing_subjects.get((row['level_code'].lower(), row['name']))
            values = subject_values(row, active, current)
            if current is None:
                Subject.objects.create(level=level, name=row['name'], **values)
            else:
                for field, value in values.items():
                    setattr(current, field, value)
                current.save()
    return result


# Ancien nom, conservé pour compatibilité.
import_stages_and_levels = import_curriculum


def _curriculum_workbook(with_examples):
    """
    Classeur à 3 feuilles (المراحل، السنوات، المواد) au format de l'import,
    rempli avec les données actuelles. Avec with_examples, une feuille vide
    reçoit des lignes d'exemple (modèle) ; sinon elle ne garde que l'en-tête.
    """
    workbook = Workbook()
    bold = Font(bold=True, color='FFFFFF')
    fill = PatternFill('solid', fgColor='0F5C47')

    def sheet(ws, columns, rows, examples):
        ws.sheet_view.rightToLeft = True
        ws.append([TEMPLATE_HEADERS[c] for c in columns])
        for cell in ws[1]:
            cell.font, cell.fill = bold, fill
        ws.freeze_panes = 'A2'
        for row in rows or (examples if with_examples else []):
            ws.append(row)
        for index, _c in enumerate(columns, start=1):
            ws.column_dimensions[ws.cell(row=1, column=index).column_letter].width = 28

    stages = Stage.objects.order_by('order_index', 'code')
    levels = Level.objects.select_related('stage').order_by('stage__order_index', 'stage__code', 'order_index', 'code')
    # Matières dans l'ordre de création (= ordre des lignes du fichier importé).
    subjects = Subject.objects.select_related('level__stage').order_by(
        'level__stage__order_index', 'level__order_index', 'level__code', 'id')

    stage_ws = workbook.active
    stage_ws.title = 'المراحل'
    sheet(stage_ws, STAGE_COLUMNS,
          [[s.code, s.name, s.order_index, s.description or ''] for s in stages],
          [['PRIM', 'المرحلة الابتدائية', 1, ''], ['COL', 'المرحلة الإعدادية', 2, '']])
    sheet(workbook.create_sheet('السنوات'), LEVEL_COLUMNS,
          [[lv.stage.code, lv.code, lv.name, lv.order_index, lv.description or ''] for lv in levels],
          [['PRIM', 'PRIM-1', 'السنة الأولى ابتدائي', 1, ''], ['PRIM', 'PRIM-2', 'السنة الثانية ابتدائي', 2, '']])
    sheet(workbook.create_sheet('المواد'), SUBJECT_COLUMNS,
          [[sub.level.code, sub.name, sub.description or '', sub.color or '', sub.icon or '', 1 if sub.is_active else 0]
           for sub in subjects],
          [['PRIM-1', 'الرياضيات', '', DEFAULT_SUBJECT_COLOR, DEFAULT_SUBJECT_ICON, 1],
           ['PRIM-1', 'اللغة العربية', '', '#3B82C4', DEFAULT_SUBJECT_ICON, 1]])
    buffer = BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def template_workbook():
    """Modèle .xlsx à remplir : données actuelles, ou lignes d'exemple si une feuille est vide."""
    return _curriculum_workbook(with_examples=True)


def export_workbook():
    """
    Export .xlsx des étapes, niveaux et matières actuels (aucune ligne
    d'exemple), au format de l'import : le fichier peut être modifié puis
    réimporté tel quel.
    """
    return _curriculum_workbook(with_examples=False)
