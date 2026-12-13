"""
assessment/teacher.py

Spécification « دور المعلم في فطين » : services partagés par le moteur et
les écrans enseignant.

- Attestation de l'enseignant (2.2 / 3.5) : confirmer ou refuser, avec
  historique (une ligne par changement, la dernière est l'attestation
  courante). Elle ne change jamais StudentProgress.status ni le parcours.
- Alertes enseignant (5.2) : une alerte ouverte n'est jamais dupliquée pour
  le même (enseignant, élève, skill, code).
- Chaîne de retours au prérequis (4.4) : profondeur limitée par
  EngineSettings.max_prereq_depth.
"""

from django.db.models import Q

from users.models import User
from .models import (
    EngineSettings, PrerequisiteReturn, SkillCertification, StudentProgress, TeacherAlert,
)

MASTERED = StudentProgress.Status.MASTERED


class CertificationError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


# ---------------------------------------------------------------------------
# Attestation
# ---------------------------------------------------------------------------

def current_certifications(student, skill_ids=None):
    """{skill_id: dernière SkillCertification} pour un élève."""
    qs = SkillCertification.objects.filter(student=student).select_related('teacher').order_by('skill_id', '-created_at', '-id')
    if skill_ids is not None:
        qs = qs.filter(skill_id__in=list(skill_ids))
    current = {}
    for cert in qs:
        current.setdefault(cert.skill_id, cert)
    return current


def user_brief(user):
    if user is None:
        return None
    return {'id': user.id, 'username': user.username, 'name': user.get_full_name() or user.username}


def certification_payload(progress, cert, history_count=0):
    """
    État de l'attestation pour l'interface :
    value : none | confirmed | rejected
    stale : la skill a changé de statut depuis l'attestation (2.2)
    """
    status = progress.status if progress else StudentProgress.Status.NOT_STARTED
    worked = bool(progress and (progress.attempts or status == MASTERED))
    value = cert.value if cert else 'none'
    return {
        'value': value,
        'confirmed': value == SkillCertification.Value.CONFIRMED,
        'rejected': value == SkillCertification.Value.REJECTED,
        'can_confirm': status == MASTERED and value != SkillCertification.Value.CONFIRMED,
        'can_reject': worked and value != SkillCertification.Value.REJECTED,
        'confirmed_by': user_brief(cert.teacher) if cert else None,  # compatibilité
        'by': user_brief(cert.teacher) if cert else None,
        'at': cert.created_at if cert else None,
        'confirmed_at': cert.created_at if cert else None,  # compatibilité
        'reason': cert.reason if cert else '',
        'note': cert.reason if cert else '',  # compatibilité
        'skill_status_at': cert.skill_status if cert else None,
        'stale': bool(cert and cert.skill_status and cert.skill_status != status),
        'history_count': history_count,
    }


def certify(student, skill, teacher, value, reason=''):
    """
    Enregistre une attestation (nouvelle ligne d'historique).
    - confirmed : seulement pour une skill maîtrisée selon le moteur ;
    - rejected  : pour une skill travaillée, raison obligatoire
      (au moins reject_reason_min_chars caractères).
    Lève CertificationError(code) sinon.
    """
    reason = (reason or '').strip()
    progress = StudentProgress.objects.filter(student=student, skill=skill).first()
    status = progress.status if progress else StudentProgress.Status.NOT_STARTED
    current = current_certifications(student, [skill.id]).get(skill.id)

    if value == SkillCertification.Value.CONFIRMED:
        if status != MASTERED:
            raise CertificationError('not_mastered', "Cette skill n'est pas encore maîtrisée par l'élève : rien à confirmer.")
        if current and current.value == value:
            raise CertificationError('already_confirmed', "La maîtrise de cette skill est déjà confirmée.")
    elif value == SkillCertification.Value.REJECTED:
        if not (progress and (progress.attempts or status == MASTERED)):
            raise CertificationError('not_started', "L'élève n'a pas encore travaillé cette skill.")
        minimum = EngineSettings.load().reject_reason_min_chars
        if len(reason) < minimum:
            raise CertificationError(
                'reason_required', f"La raison du refus est obligatoire (au moins {minimum} caractères).",
            )
        if current and current.value == value and current.reason == reason:
            raise CertificationError('unchanged', "Cette attestation est déjà enregistrée.")
    else:
        raise CertificationError('invalid_value', "value doit être 'confirmed' ou 'rejected'.")

    return SkillCertification.objects.create(
        student=student, skill=skill, teacher=teacher, value=value, reason=reason, skill_status=status,
    )


def certify_all(students, teacher, skill_ids=None, note=''):
    """
    « تأكيد الكل » : confirme toutes les skills maîtrisées des élèves sur
    lesquelles l'enseignant ne s'est pas encore prononcé. Retourne le nombre
    d'attestations créées.
    """
    created = 0
    progress_qs = StudentProgress.objects.filter(student__in=students, status=MASTERED)
    if skill_ids is not None:
        progress_qs = progress_qs.filter(skill_id__in=list(skill_ids))
    pairs = list(progress_qs.values_list('student_id', 'skill_id'))
    already = set(
        SkillCertification.objects.filter(student__in=students).values_list('student_id', 'skill_id')
    )
    for student_id, skill_id in pairs:
        if (student_id, skill_id) in already:
            continue
        SkillCertification.objects.create(
            student_id=student_id, skill_id=skill_id, teacher=teacher,
            value=SkillCertification.Value.CONFIRMED, reason=note, skill_status=MASTERED,
        )
        created += 1
    return created


# ---------------------------------------------------------------------------
# Alertes
# ---------------------------------------------------------------------------

def teachers_of(student):
    """Enseignants des classes actives de l'élève."""
    return User.objects.filter(
        role=User.Role.TEACHER, teaching_classrooms__students=student, teaching_classrooms__is_active=True,
    ).distinct()


def raise_alert(student, code, skill=None, data=None):
    """Crée l'alerte pour chaque enseignant de l'élève, sans doublon ouvert."""
    alerts = []
    for teacher in teachers_of(student):
        alert, created = TeacherAlert.objects.get_or_create(
            teacher=teacher, student=student, skill=skill, code=code, status=TeacherAlert.Status.OPEN,
            defaults={'data': data or {}},
        )
        if not created and data:
            alert.data = data  # données à jour, sans nouvelle alerte
            alert.save(update_fields=['data'])
        alerts.append(alert)
    return alerts


def open_alerts_query(teacher):
    return TeacherAlert.objects.filter(teacher=teacher, status=TeacherAlert.Status.OPEN)


# ---------------------------------------------------------------------------
# Chaîne de retours au prérequis (4.4)
# ---------------------------------------------------------------------------

def return_chain(student, skill):
    """
    Skills qui ont mené (par des retours actifs) jusqu'à `skill`, de la skill
    d'origine à la plus récente. Sa longueur est la profondeur actuelle.
    """
    chain, current, seen = [], skill, {skill.id}
    while True:
        ret = (
            PrerequisiteReturn.objects
            .filter(student=student, to_skill=current, status=PrerequisiteReturn.Status.ACTIVE)
            .select_related('from_skill').order_by('-created_at').first()
        )
        if ret is None or ret.from_skill_id in seen:
            break
        chain.append(ret.from_skill)
        seen.add(ret.from_skill_id)
        current = ret.from_skill
    return list(reversed(chain))


def skill_ref(skill):
    return {'id': skill.id, 'code': skill.code, 'name': skill.name}


def students_filter_for(user):
    """Q() des élèves visibles par `user` (enseignant : ses classes ; admin : tous)."""
    if user.role == User.Role.TEACHER:
        return Q(classrooms__teachers=user, classrooms__is_active=True)
    return Q()
