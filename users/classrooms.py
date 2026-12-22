"""
users/classrooms.py

Règles d'appartenance d'un élève à une classe :

- une classe a UN seul enseignant, et un élève est dans UNE seule classe :
  il est donc suivi par un seul enseignant. Ajouter l'élève à une classe le
  retire de l'autre (transfert) ;
- en entrant dans une classe, il prend la wilaya, le niveau (donc les
  unités du niveau) et l'école de la classe ;
- un enseignant ne peut déplacer un élève qu'entre SES classes (ou prendre
  un élève sans classe) ; vers ou depuis la classe d'un autre enseignant,
  seul un administrateur peut le faire.

Le signal (m2m_changed) applique les deux premières règles partout, y
compris depuis l'admin Django ; les vues vérifient la troisième.
"""

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models.signals import m2m_changed
from django.dispatch import receiver

from .models import Classroom, StudentProfile, User

ADMIN_ROLES = (User.Role.ADMIN, User.Role.REGIONAL_ADMIN)

ONE_TEACHER_MESSAGE = "Une classe n'a qu'un seul enseignant : ses élèves sont suivis par lui seul."


def check_one_teacher(classroom, teacher_ids):
    """Lève ValidationError si la classe aurait plus d'un enseignant."""
    others = set(classroom.teachers.values_list('pk', flat=True)) if classroom.pk else set()
    if len(others | set(teacher_ids)) > 1:
        raise ValidationError(ONE_TEACHER_MESSAGE)


def internal_email(username):
    """Email interne pour un élève sans email (l'email est unique dans la base)."""
    return f'{username}@eleves.fatin.local'


def current_classroom(student, exclude=None):
    qs = Classroom.objects.filter(students=student)
    if exclude is not None:
        qs = qs.exclude(pk=exclude.pk)
    return qs.order_by('id').first()


def can_place(user, student, target):
    """
    Vrai si `user` peut mettre `student` dans la classe `target`.
    Enseignant : `target` est une de ses classes, et l'élève n'a pas de
    classe ou est déjà dans une de ses classes.
    """
    if user.role in ADMIN_ROLES:
        return True
    if user.role != User.Role.TEACHER or not target.teachers.filter(pk=user.pk).exists():
        return False
    source = current_classroom(student, exclude=target)
    return source is None or source.teachers.filter(pk=user.pk).exists()


def sync_student_with_classroom(student, classroom):
    """L'élève prend la wilaya, le niveau et l'école de sa classe."""
    fields = []
    if classroom.wilaya_id and student.wilaya_id != classroom.wilaya_id:
        student.wilaya_id = classroom.wilaya_id
        fields.append('wilaya')
    if classroom.school and student.school != classroom.school:
        student.school = classroom.school
        fields.append('school')
    if fields:
        student.save(update_fields=fields)
    profile, _created = StudentProfile.objects.get_or_create(user=student)
    if profile.level_id != classroom.level_id:
        profile.level_id = classroom.level_id
        profile.save(update_fields=['level'])


@receiver(m2m_changed, sender=Classroom.students.through)
def one_classroom_per_student(sender, instance, action, reverse, pk_set, **kwargs):
    """Après un ajout : retire l'élève de ses autres classes et le synchronise."""
    if action != 'post_add' or not pk_set:
        return
    if reverse:  # student.classrooms.add(classroom, ...)
        student = instance
        keep = Classroom.objects.filter(pk__in=pk_set).order_by('-id').first()
        pairs = [(student, keep)]
    else:  # classroom.students.add(student, ...)
        pairs = [(student, instance) for student in User.objects.filter(pk__in=pk_set)]
    with transaction.atomic():
        for student, classroom in pairs:
            for other in Classroom.objects.filter(students=student).exclude(pk=classroom.pk):
                other.students.remove(student)
            sync_student_with_classroom(student, classroom)


@receiver(m2m_changed, sender=Classroom.teachers.through)
def one_teacher_per_classroom(sender, instance, action, reverse, pk_set, **kwargs):
    """Dernier garde-fou (admin, shell, API) : jamais deux enseignants dans une classe."""
    if action != 'pre_add' or not pk_set:
        return
    if reverse:  # teacher.teaching_classrooms.add(classroom, ...)
        for classroom in Classroom.objects.filter(pk__in=pk_set):
            check_one_teacher(classroom, {instance.pk})
    else:
        check_one_teacher(instance, pk_set)
