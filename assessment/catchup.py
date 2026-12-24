"""
assessment/catchup.py

Rattrapage d'un élève arrivé en retard (spécification « دور المعلم », 2.4,
2.5, 3.7 et 4.5, adaptées) :

- l'enseignant envoie un « اختبار الاستدراك » : les skills des leçons que
  sa classe a déjà vues (semaine de la leçon < semaine de la classe) et que
  l'élève ne maîtrise pas ;
- l'élève travaille ces skills avec le moteur habituel (groupes,
  interventions, série de réponses justes) ; seule la maîtrise requise
  change : EngineSettings.catchup_threshold (70 %) au lieu de
  high_threshold (80 %) ;
- une skill maîtrisée sort de la liste ; quand toutes le sont, le test est
  terminé, l'élève a rattrapé sa classe et l'enseignant reçoit l'alerte
  PLACEMENT_DONE.
"""

import copy
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from curriculum.models import AcademicYear, Lesson
from skills.models import Skill

from . import path as student_path
from . import teacher as teacher_svc
from .models import CatchUpItem, CatchUpPlan, EngineSettings, StudentProgress, TeacherAlert

MASTERED = StudentProgress.Status.MASTERED
OPEN = CatchUpItem.Status.OPEN


class CatchUpError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


# ---------------------------------------------------------------------------
# Semaine de la classe et proposition de skills
# ---------------------------------------------------------------------------

def class_week(classroom):
    """Semaine de la classe : saisie par l'enseignant, sinon calendrier scolaire."""
    if classroom is not None and classroom.current_week:
        return classroom.current_week
    return AcademicYear.current_week()


def proposal(student, classroom, week=None):
    """
    Skills proposées pour le test : leçons publiées du niveau de la classe
    dont la semaine est AVANT `week`, et que l'élève ne maîtrise pas.
    Retourne (week, [unités avec leurs skills], ordre des skill ids).
    """
    week = week or class_week(classroom)
    if not week:
        return None, [], []
    level_id = classroom.level_id if classroom is not None else None
    lessons = (
        Lesson.objects.filter(unit__is_published=True, is_published=True)
        .select_related('unit__subject')
        .order_by('unit__subject__name', 'unit__order_index', 'order_index', 'id')
    )
    if level_id:
        lessons = lessons.filter(unit__subject__level_id=level_id)
    # Seulement les unités visibles par l'élève (sans classe ou de sa classe).
    lessons = lessons.filter(unit__in=student_path.visible_units(student))
    lessons = [lesson for lesson in lessons if (student_path.lesson_week(lesson) or 0) and student_path.lesson_week(lesson) < week]
    skills = (
        Skill.objects.filter(goal__lesson__in=lessons)
        .select_related('goal__lesson__unit')
        .order_by('goal__lesson__unit__order_index', 'goal__lesson__order_index', 'goal__order_index', 'id')
    )
    mastered = set(
        StudentProgress.objects.filter(student=student, status=MASTERED).values_list('skill_id', flat=True)
    )
    open_items = set(CatchUpItem.objects.filter(student=student, status=OPEN).values_list('skill_id', flat=True))
    progress = {p.skill_id: p for p in StudentProgress.objects.filter(student=student, skill__in=skills)}

    rows = sorted(
        (sk for sk in skills if sk.id not in mastered),
        key=lambda sk: (
            student_path.lesson_week(sk.goal.lesson), sk.goal.lesson.unit.order_index,
            sk.goal.lesson.order_index, sk.goal.order_index, sk.id,
        ),
    )
    units, by_unit = [], {}
    for sk in rows:
        unit = sk.goal.lesson.unit
        if unit.id not in by_unit:
            by_unit[unit.id] = {'id': unit.id, 'code': unit.code, 'title': unit.title, 'skills': []}
            units.append(by_unit[unit.id])
        p = progress.get(sk.id)
        by_unit[unit.id]['skills'].append({
            'id': sk.id, 'code': sk.code, 'name': sk.name,
            'lesson': {'id': sk.goal.lesson.id, 'title': sk.goal.lesson.title},
            'week': student_path.lesson_week(sk.goal.lesson),
            'status': p.status if p else StudentProgress.Status.NOT_STARTED,
            'mastery': float(p.mastery) if p else 0.0,
            'already_in_catch_up': sk.id in open_items,
        })
    return week, units, [sk.id for sk in rows]


# ---------------------------------------------------------------------------
# Création, annulation
# ---------------------------------------------------------------------------

@transaction.atomic
def create_plan(student, teacher, classroom, skill_ids, week=None, note=''):
    """
    Crée le test de rattrapage. Ignore les skills déjà maîtrisées ou déjà
    dans une liste de rattrapage ouverte. L'ordre suit les semaines des leçons.
    """
    settings = EngineSettings.load()
    skills = list(
        Skill.objects.filter(pk__in=skill_ids or []).select_related('goal__lesson__unit')
    )
    if not skills:
        raise CatchUpError('no_skills', "Choisissez au moins une skill pour le test de rattrapage.")
    mastered = set(
        StudentProgress.objects.filter(student=student, skill__in=skills, status=MASTERED).values_list('skill_id', flat=True)
    )
    taken = set(
        CatchUpItem.objects.filter(student=student, skill__in=skills, status=OPEN).values_list('skill_id', flat=True)
    )
    skills = [sk for sk in skills if sk.id not in mastered and sk.id not in taken]
    if not skills:
        raise CatchUpError('nothing_to_catch_up', "L'élève maîtrise déjà ces skills ou les a déjà dans son rattrapage.")
    skills.sort(key=lambda sk: (
        student_path.lesson_week(sk.goal.lesson) or 0, sk.goal.lesson.unit.order_index,
        sk.goal.lesson.order_index, sk.goal.order_index, sk.id,
    ))
    plan = CatchUpPlan.objects.create(
        student=student, teacher=teacher, classroom=classroom, class_week=week,
        threshold=settings.catchup_threshold, note=(note or '').strip(),
    )
    CatchUpItem.objects.bulk_create([
        CatchUpItem(plan=plan, student=student, skill=sk, priority=i + 1) for i, sk in enumerate(skills)
    ])
    return plan


@transaction.atomic
def cancel_plan(plan):
    if plan.status in (CatchUpPlan.Status.DONE, CatchUpPlan.Status.CANCELLED):
        raise CatchUpError('closed', "Ce test de rattrapage est déjà terminé ou annulé.")
    plan.items.filter(status=OPEN).update(status=CatchUpItem.Status.CANCELLED)
    plan.status = CatchUpPlan.Status.CANCELLED
    plan.finished_at = timezone.now()
    plan.save(update_fields=['status', 'finished_at'])
    return plan


# ---------------------------------------------------------------------------
# Moteur
# ---------------------------------------------------------------------------

def open_item(student, skill):
    return (
        CatchUpItem.objects.filter(student=student, skill=skill, status=OPEN)
        .select_related('plan').first()
    )


def settings_for(progress, settings):
    """
    Réglages du moteur pour cette skill : identiques, sauf la maîtrise
    requise si la skill est dans le rattrapage ouvert de l'élève.
    """
    item = open_item(progress.student, progress.skill)
    if item is None:
        return settings
    threshold = Decimal(str(item.plan.threshold))
    if not (Decimal(str(settings.low_threshold)) < threshold <= Decimal(str(settings.high_threshold))):
        return settings
    effective = copy.copy(settings)
    effective.high_threshold = threshold
    return effective


def mastery_threshold(student, skill, settings=None):
    """Maîtrise requise affichée à l'élève pour cette skill."""
    settings = settings or EngineSettings.load()
    item = open_item(student, skill)
    return float(item.plan.threshold) if item is not None else float(settings.high_threshold)


def on_evaluation(progress, decision_value, mastery):
    """Appelé après chaque évaluation de groupe."""
    item = open_item(progress.student, progress.skill)
    if item is None:
        return
    plan = item.plan
    if plan.status == CatchUpPlan.Status.SENT:
        plan.status = CatchUpPlan.Status.IN_PROGRESS
        plan.save(update_fields=['status'])
    if progress.status == MASTERED:
        item.status = CatchUpItem.Status.DONE
        item.mastery = mastery
        item.done_at = timezone.now()
        item.save(update_fields=['status', 'mastery', 'done_at'])
        _finish_if_complete(plan)


def _finish_if_complete(plan):
    if plan.items.filter(status=OPEN).exists():
        return
    plan.status = CatchUpPlan.Status.DONE
    plan.finished_at = timezone.now()
    plan.save(update_fields=['status', 'finished_at'])
    done = plan.items.filter(status=CatchUpItem.Status.DONE).count()
    teacher_svc.raise_alert(plan.student, TeacherAlert.Code.PLACEMENT_DONE, data={
        'plan': plan.id, 'skills_done': done, 'class_week': plan.class_week,
    })


# ---------------------------------------------------------------------------
# Lecture
# ---------------------------------------------------------------------------

def item_payload(item, progress=None):
    skill = item.skill
    return {
        'id': item.id,
        'skill': {'id': skill.id, 'code': skill.code, 'name': skill.name},
        'lesson': {'id': skill.goal.lesson.id, 'title': skill.goal.lesson.title},
        'week': student_path.lesson_week(skill.goal.lesson),
        'priority': item.priority,
        'status': item.status,
        'skill_status': progress.status if progress else StudentProgress.Status.NOT_STARTED,
        'mastery': float(progress.mastery) if progress else 0.0,
        'mastery_at_done': float(item.mastery) if item.mastery is not None else None,
        'done_at': item.done_at,
    }


def plan_payload(plan):
    items = list(plan.items.select_related('skill__goal__lesson'))
    progress = {
        p.skill_id: p for p in StudentProgress.objects.filter(student=plan.student, skill__in=[i.skill_id for i in items])
    }
    done = sum(1 for i in items if i.status == CatchUpItem.Status.DONE)
    total = sum(1 for i in items if i.status != CatchUpItem.Status.CANCELLED) or len(items)
    return {
        'id': plan.id,
        'student_id': plan.student_id,
        'teacher': teacher_svc.user_brief(plan.teacher) if plan.teacher else None,
        'classroom': {'id': plan.classroom.id, 'name': plan.classroom.name} if plan.classroom else None,
        'class_week': plan.class_week,
        'threshold': float(plan.threshold),
        'status': plan.status,
        'note': plan.note,
        'created_at': plan.created_at,
        'finished_at': plan.finished_at,
        'progress': {'done': done, 'total': total},
        'items': [item_payload(i, progress.get(i.skill_id)) for i in items],
    }


def open_items(student):
    """Liste de rattrapage ouverte de l'élève, par ordre de priorité."""
    items = list(
        CatchUpItem.objects.filter(student=student, status=OPEN)
        .select_related('skill__goal__lesson', 'plan')
        .order_by('plan__created_at', 'priority', 'id')
    )
    progress = {
        p.skill_id: p for p in StudentProgress.objects.filter(student=student, skill__in=[i.skill_id for i in items])
    }
    return [{**item_payload(i, progress.get(i.skill_id)), 'threshold': float(i.plan.threshold)} for i in items]
