"""
curriculum/ownership.py

Chaque enseignant ne voit et ne modifie que le contenu qu'il a ajouté
(« محتواي ») : ses unités (Unit.created_by) et tout ce qu'elles contiennent
(leçons, objectifs, skills, chunks, prérequis).

- Enseignant : listes et détails filtrés sur ses unités ; une autre unité
  (ou son contenu) répond 404 ; créer un élément sous l'unité d'un autre
  enseignant répond 403.
- Administrateurs (admin, admin régional) : tout, comme avant.
- Élèves : inchangé (lecture ; ce qu'ils voient est décidé par leur parcours).
"""

from rest_framework.exceptions import PermissionDenied

from users.models import User

NOT_YOURS = "Ce contenu appartient à un autre enseignant : vous ne pouvez travailler que sur vos propres unités."


def is_teacher(user):
    return bool(user and user.is_authenticated and user.role == User.Role.TEACHER)


def unit_of(obj):
    """Unité à laquelle appartient un objet de contenu (Unit, Lesson, Goal, Skill, Chunk)."""
    from skills.models import Chunk, Skill
    from .models import Goal, Lesson, Unit

    if isinstance(obj, Unit):
        return obj
    if isinstance(obj, Lesson):
        return obj.unit
    if isinstance(obj, Goal):
        return obj.lesson.unit
    if isinstance(obj, Skill):
        return obj.goal.lesson.unit
    if isinstance(obj, Chunk):
        return obj.skill.goal.lesson.unit
    return None


def ensure_owner(user, obj):
    """403 si un enseignant vise un contenu (ou un parent) qui n'est pas à lui."""
    if not is_teacher(user) or obj is None:
        return
    unit = unit_of(obj)
    if unit is not None and unit.created_by_id != user.id:
        raise PermissionDenied(NOT_YOURS)


class TeacherOwnContentMixin:
    """
    À mettre devant un ModelViewSet de contenu.

    owner_path   : chemin ORM vers l'auteur de l'unité (ex. 'unit__created_by').
    parent_fields: champs du corps dont l'objet doit appartenir à l'enseignant
                   (ex. ('unit',) pour une leçon, ('skill', 'prerequisite') pour un prérequis).
    """
    owner_path = 'created_by'
    parent_fields = ()

    def get_queryset(self):
        qs = super().get_queryset()
        if is_teacher(self.request.user):
            qs = qs.filter(**{self.owner_path: self.request.user})
        return qs

    def _check_parents(self, serializer):
        for field in self.parent_fields:
            ensure_owner(self.request.user, serializer.validated_data.get(field))

    def perform_create(self, serializer):
        self._check_parents(serializer)
        super().perform_create(serializer)

    def perform_update(self, serializer):
        self._check_parents(serializer)
        super().perform_update(serializer)
