"""
analytics/views.py

Implémente les deux requêtes du scénario "Ahmed / Sarah" (Partie 6,
Étapes 12 et 13) : tableau de bord de classe et analyse détaillée des
erreurs d'un étudiant. Aucune table dédiée : tout est calculé à la volée
(voir Partie 7.3, "Points de vigilance").
"""

from datetime import timedelta

from django.db.models import Avg, Count, Max, Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import permissions
from rest_framework.response import Response
from rest_framework.views import APIView

from django.db.models.functions import TruncDate

from django.db import transaction
from rest_framework import status
from rest_framework.exceptions import PermissionDenied

from collections import Counter

from assessment import engine as answer_engine, path as student_path, teacher as teacher_svc
from assessment.evaluation import mastery_level as compute_mastery_level
from assessment.models import (
    EngineSettings, ErrorCategory, ExerciseGroup, Intervention, LogAnswer, PrerequisiteReturn,
    SkillCertification, StudentProgress, TeacherAlert,
)
from curriculum.models import Goal, Lesson, Unit
from skills.models import Chunk, Skill
from users.models import Classroom, User, Wilaya, can_follow_student, students_of_teacher
from .serializers import (
    ClassDashboardRowSerializer,
    StudentErrorAnalysisRowSerializer,
    ReportsOverviewSerializer,
    ReportsUsageSerializer,
    TeacherDashboardOverviewSerializer,
    UnitPerformanceRowSerializer,
)


class IsTeacherOrAdmin(permissions.BasePermission):
    def has_permission(self, request, view):
        return bool(
            request.user
            and request.user.is_authenticated
            and request.user.role in (User.Role.TEACHER, User.Role.REGIONAL_ADMIN, User.Role.ADMIN)
        )


class IsAdminOrRegionalAdmin(permissions.BasePermission):
    """
    Réservé aux administrateurs système/régionaux - pas aux enseignants.
    """

    def has_permission(self, request, view):
        return bool(
            request.user
            and request.user.is_authenticated
            and request.user.role in (User.Role.REGIONAL_ADMIN, User.Role.ADMIN)
        )


# Seuils du signal "يحتاجون متابعة" (écrans Teacher / T10).
ATTENTION_INACTIVE_DAYS = 5
ATTENTION_CONCEPT_ERRORS = 3
ATTENTION_LOW_MASTERY = 0.5


def _attention_reason(row):
    """
    Raison principale pour laquelle un étudiant a besoin d'un suivi, par
    ordre de priorité ; None si tout va bien.
    """
    if row['concept_errors_14d'] >= ATTENTION_CONCEPT_ERRORS:
        return 'concept_errors'
    if row['blocked_skills'] > 0:
        return 'redirects'
    if row['inactive_days'] is not None and row['inactive_days'] >= ATTENTION_INACTIVE_DAYS:
        return 'inactive'
    if row['skills_started'] and row['average_mastery'] < ATTENTION_LOW_MASTERY:
        return 'low_mastery'
    return None


def students_progress_rows(level_id=None, students=None):
    """
    Ligne par étudiant : nombre de skills commencées/maîtrisées, mastery
    moyen et dernière activité. Partagé par ClassDashboardView et
    TeacherDashboardStudentsProgressView (Étape 12 du scénario).
    Inclut le signal de suivi (needs_attention / attention_reason).
    """
    if students is None:
        students = User.objects.filter(role=User.Role.STUDENT)
    students = students.filter(role=User.Role.STUDENT).select_related('wilaya')

    if level_id:
        students = students.filter(student_profile__level_id=level_id)

    since_14d = timezone.now() - timedelta(days=14)
    concept_errors = dict(
        LogAnswer.objects.filter(
            student__in=students, is_correct=False,
            error_type=ErrorCategory.CONCEPT, timestamp__gte=since_14d,
        ).values('student').annotate(n=Count('id')).values_list('student', 'n')
    )
    blocked = dict(
        StudentProgress.objects.filter(student__in=students, attempts__gte=3, mastery__lt=0.5)
        .exclude(status=StudentProgress.Status.MASTERED)
        .values('student').annotate(n=Count('id')).values_list('student', 'n')
    )
    # Retours aux prérequis en cours et cas à revoir par l'enseignant
    # (Decision Engine, section 8 du guide MVP).
    for student_id, n in (
        PrerequisiteReturn.objects.filter(
            student__in=students,
            status__in=[PrerequisiteReturn.Status.ACTIVE, PrerequisiteReturn.Status.TEACHER_REVIEW],
        ).values('student').annotate(n=Count('id')).values_list('student', 'n')
    ):
        blocked[student_id] = blocked.get(student_id, 0) + n
    today = timezone.now()

    students = students.annotate(
        skills_started=Count('progress__skill', distinct=True),
        skills_mastered=Count(
            'progress__skill',
            filter=Q(progress__status=StudentProgress.Status.MASTERED),
            distinct=True,
        ),
        average_mastery=Avg('progress__mastery'),
        last_active=Max('progress__last_activity'),
    ).order_by('-average_mastery')

    rows = []
    for s in students:
        row = {
            'student_id': s.id,
            'username': s.username,
            'first_name': s.first_name,
            'last_name': s.last_name,
            'skills_started': s.skills_started,
            'skills_mastered': s.skills_mastered,
            'average_mastery': float(s.average_mastery) if s.average_mastery is not None else 0.0,
            'last_active': s.last_active,
            'wilaya_name': s.wilaya.name if s.wilaya else None,
            'inactive_days': (today - s.last_active).days if s.last_active else None,
            'concept_errors_14d': concept_errors.get(s.id, 0),
            'blocked_skills': blocked.get(s.id, 0),
        }
        row['attention_reason'] = _attention_reason(row)
        row['needs_attention'] = row['attention_reason'] is not None
        rows.append(row)
    return rows


def _incomplete_skills():
    """Skills sans le minimum de chunks (1 rule, 1 example, 2 practice)."""
    return Skill.objects.annotate(
        n_rule=Count('chunks', filter=Q(chunks__chunk_type=Chunk.ChunkType.RULE)),
        n_example=Count('chunks', filter=Q(chunks__chunk_type=Chunk.ChunkType.EXAMPLE)),
        n_practice=Count('chunks', filter=Q(chunks__chunk_type=Chunk.ChunkType.PRACTICE)),
    ).filter(Q(n_rule__lt=1) | Q(n_example__lt=1) | Q(n_practice__lt=2))


def _daily_activity(logs, days):
    """Tentatives / réponses correctes par jour sur la fenêtre (graphe "النشاط")."""
    start = timezone.localdate() - timedelta(days=days - 1)
    per_day = {
        row['day']: row
        for row in logs.annotate(day=TruncDate('timestamp')).values('day')
        .annotate(attempts=Count('id'), correct=Count('id', filter=Q(is_correct=True)))
    }
    out = []
    for offset in range(days):
        day = start + timedelta(days=offset)
        row = per_day.get(day, {})
        out.append({'date': day.isoformat(), 'attempts': row.get('attempts', 0), 'correct': row.get('correct', 0)})
    return out


def _classroom_students(request):
    """
    Filtre ?classroom=<id> : élèves de cette classe (un enseignant ne peut
    demander que ses propres classes). Sans le paramètre : None (pas de filtre).
    """
    classroom_id = request.query_params.get('classroom')
    if not classroom_id:
        return None
    classrooms = Classroom.objects.all()
    if request.user.role == User.Role.TEACHER:
        classrooms = classrooms.filter(teachers=request.user)
    classroom = get_object_or_404(classrooms, pk=classroom_id)
    return classroom.students.all()


def visible_students(request):
    """
    Élèves que l'utilisateur peut suivre : enseignant -> élèves de ses
    classes actives ; administrateurs -> tous. Filtre ?classroom= appliqué.
    """
    students = User.objects.filter(role=User.Role.STUDENT)
    if request.user.role == User.Role.TEACHER:
        students = students_of_teacher(request.user)
    in_classroom = _classroom_students(request)
    if in_classroom is not None:
        students = students.filter(pk__in=in_classroom.values('pk'))
    return students


def _followed_student(request, student_id):
    """Élève consultable par l'utilisateur (enseignant : élèves de ses classes)."""
    student = get_object_or_404(User, pk=student_id, role=User.Role.STUDENT)
    if not can_follow_student(request.user, student):
        raise PermissionDenied("Cet élève n'appartient à aucune de vos classes.")
    return student


_user_brief = teacher_svc.user_brief


def _skill_detail(entry, last_groups, settings, certs=None, history=None):
    """Détail d'une skill pour la fiche élève (vue enseignant)."""
    skill, progress = entry['skill'], entry['progress']
    group = last_groups.get(skill.id)
    if group is not None:
        level = group.mastery_level or None
    elif progress is not None and progress.attempts:
        level = compute_mastery_level(progress.mastery, settings)
    else:
        level = None
    intervention = progress.active_intervention if progress and progress.active_intervention_id else None
    if intervention is not None and intervention.status != Intervention.Status.IN_PROGRESS:
        intervention = None
    return {
        'id': skill.id,
        'code': skill.code,
        'name': skill.name,
        'skill_type': skill.skill_type,
        'status': entry['status'],  # mastered | in_progress | available | locked
        'mastery': float(progress.mastery) if progress else 0.0,
        'mastery_level': level,  # low | medium | high | None (pas encore évaluée)
        'attempts': progress.attempts if progress else 0,
        'correct_count': progress.correct_count if progress else 0,
        'consecutive_correct': progress.consecutive_correct if progress else 0,
        'last_error_type': progress.last_error_type if progress else None,
        'started_at': progress.started_at if progress else None,
        'mastered_at': progress.mastered_at if progress else None,
        'last_activity': progress.last_activity if progress else None,
        'last_evaluation': (
            {
                'date': group.evaluated_at,
                'total_attempts': group.total_attempts,
                'correct_answers': group.correct_answers,
                'mastery': float(group.mastery) if group.mastery is not None else None,
                'dominant_error_type': group.dominant_error_type or None,
                'error_frequency': group.error_frequency,
                'decision': group.decision,
            }
            if group is not None else None
        ),
        'missing_prerequisites': [
            {'id': p.id, 'code': p.code, 'name': p.name} for p in entry.get('missing_prerequisites', [])
        ],
        # 3.3 : intervention en cours, s'il y en a une.
        'intervention': (
            {
                'error_type': intervention.error_type,
                'step_index': min(intervention.current_step + 1, len(intervention.sequence)),
                'steps_total': len(intervention.sequence),
            }
            if intervention is not None else None
        ),
        # 2.2 / 3.5 : attestation de l'enseignant (dernière ligne de l'historique).
        'teacher_confirmation': teacher_svc.certification_payload(
            progress, (certs or {}).get(skill.id), (history or {}).get(skill.id, 0),
        ),
    }


class StudentSkillsDetailView(APIView):
    """
    GET /api/analytics/students/<student_id>/skills/?subject=<id>&status=<status>

    Fiche élève (vue enseignant) : pour chaque matière, unités -> leçons ->
    skills avec statut, mastery, niveau de maîtrise (low/medium/high),
    tentatives, dernière évaluation, prérequis manquants et confirmation
    de l'enseignant. Un enseignant n'accède qu'aux élèves de ses classes.
    """
    permission_classes = [IsTeacherOrAdmin]

    def get(self, request, student_id):
        student = _followed_student(request, student_id)
        subjects = list(student_path.student_subjects(student))
        subject_id = request.query_params.get('subject')
        if subject_id:
            subjects = [s for s in subjects if str(s.id) == str(subject_id)]
        status_filter = request.query_params.get('status')

        settings = EngineSettings.load()
        last_groups = {}
        for group in (
            ExerciseGroup.objects.filter(student=student, evaluated_at__isnull=False)
            .order_by('skill_id', '-evaluated_at', '-id')
        ):
            last_groups.setdefault(group.skill_id, group)

        certs = teacher_svc.current_certifications(student)
        history = Counter(SkillCertification.objects.filter(student=student).values_list('skill_id', flat=True))

        totals = {'skills_total': 0, 'mastered': 0, 'confirmed': 0, 'rejected': 0, 'to_confirm': 0,
                  'in_progress': 0, 'not_started': 0, 'by_level': {'low': 0, 'medium': 0, 'high': 0}}
        out_subjects = []
        for subject in subjects:
            path = student_path.build_subject_path(student, subject)
            units = []
            for u in path['units']:
                lessons = []
                for l in u['lessons']:
                    skills = []
                    for entry in l['skills']:
                        detail = _skill_detail(entry, last_groups, settings, certs, history)
                        totals['skills_total'] += 1
                        if detail['status'] == 'mastered':
                            totals['mastered'] += 1
                        elif detail['attempts']:
                            totals['in_progress'] += 1
                        else:
                            totals['not_started'] += 1
                        cert = detail['teacher_confirmation']
                        if cert['confirmed']:
                            totals['confirmed'] += 1
                        elif cert['rejected']:
                            totals['rejected'] += 1
                        if cert['can_confirm'] and cert['value'] == 'none':
                            totals['to_confirm'] += 1
                        if detail['mastery_level']:
                            totals['by_level'][detail['mastery_level']] += 1
                        if status_filter and detail['status'] != status_filter:
                            continue
                        skills.append(detail)
                    lessons.append({'id': l['lesson'].id, 'code': l['lesson'].code,
                                    'title': l['lesson'].title, 'status': l['status'], 'skills': skills})
                units.append({'id': u['unit'].id, 'code': u['unit'].code, 'title': u['unit'].title,
                              'status': u['status'], 'lessons': lessons})
            out_subjects.append({'id': subject.id, 'name': subject.name,
                                 'current_week': path['current_week'], 'units': units})

        return Response({
            'student': {
                'id': student.id, 'username': student.username,
                'first_name': student.first_name, 'last_name': student.last_name,
                'classrooms': [
                    {'id': c.id, 'name': c.name}
                    for c in student.classrooms.filter(is_active=True).order_by('name')
                ],
            },
            'summary': totals,
            'subjects': out_subjects,
        })


def _certification_response(student, skill, cert=None):
    progress = StudentProgress.objects.filter(student=student, skill=skill).first()
    if cert is None:
        cert = teacher_svc.current_certifications(student, [skill.id]).get(skill.id)
    payload = teacher_svc.certification_payload(
        progress, cert, SkillCertification.objects.filter(student=student, skill=skill).count(),
    )
    return {
        'student_id': student.id,
        'skill': teacher_svc.skill_ref(skill),
        'status': progress.status if progress else StudentProgress.Status.NOT_STARTED,
        'mastery': float(progress.mastery) if progress else 0.0,
        'teacher_confirmation': payload,
        'certification': payload,
    }


def _certify(request, student, skill, value, reason):
    try:
        with transaction.atomic():
            cert = teacher_svc.certify(student, skill, request.user, value, reason)
    except teacher_svc.CertificationError as error:
        current = teacher_svc.current_certifications(student, [skill.id]).get(skill.id)
        body = {'detail': error.message, 'code': error.code}
        if error.code == 'already_confirmed' and current is not None:
            body.update(confirmed_by=_user_brief(current.teacher), confirmed_at=current.created_at)
        return Response(body, status=status.HTTP_400_BAD_REQUEST)
    return Response(_certification_response(student, skill, cert))


class SkillCertificationView(APIView):
    """
    GET  /api/analytics/students/<id>/skills/<skill_id>/certification/
         -> attestation courante + historique complet (le plus récent d'abord)
    POST /api/analytics/students/<id>/skills/<skill_id>/certification/
         {"value": "confirmed" | "rejected", "reason": "..."}

    2.2 / 3.5 : confirmer (skill maîtrisée) ou refuser avec une raison
    obligatoire (>= reject_reason_min_chars). Chaque changement ajoute une
    ligne d'historique. Ne change jamais le statut ni le parcours de l'élève.
    """
    permission_classes = [IsTeacherOrAdmin]

    def get(self, request, student_id, skill_id):
        student = _followed_student(request, student_id)
        skill = get_object_or_404(Skill, pk=skill_id)
        history = SkillCertification.objects.filter(student=student, skill=skill).select_related('teacher')
        return Response({
            **_certification_response(student, skill),
            'history': [
                {'value': c.value, 'reason': c.reason, 'by': _user_brief(c.teacher),
                 'at': c.created_at, 'skill_status_at': c.skill_status}
                for c in history
            ],
        })

    def post(self, request, student_id, skill_id):
        student = _followed_student(request, student_id)
        skill = get_object_or_404(Skill, pk=skill_id)
        return _certify(request, student, skill, request.data.get('value'), request.data.get('reason'))


class ConfirmSkillMasteryView(APIView):
    """
    POST /api/analytics/students/<id>/skills/<skill_id>/confirm-mastery/  {"note": "..."}

    Raccourci conservé pour compatibilité : équivaut à
    certification/ avec {"value": "confirmed", "reason": note}.
    """
    permission_classes = [IsTeacherOrAdmin]

    def post(self, request, student_id, skill_id):
        student = _followed_student(request, student_id)
        skill = get_object_or_404(Skill, pk=skill_id)
        return _certify(request, student, skill, SkillCertification.Value.CONFIRMED, request.data.get('note'))


class SkillAnswersView(APIView):
    """
    GET /api/analytics/students/<id>/skills/<skill_id>/answers/

    3.3, 3e niveau de la fiche élève : chaque réponse à un exercice de la
    skill, dans l'ordre chronologique : question, choix de l'élève, bonne
    réponse, juste/faux, type d'erreur et message de feedback.
    """
    permission_classes = [IsTeacherOrAdmin]

    CONTEXT = {True: 'group', False: 'free'}

    def get(self, request, student_id, skill_id):
        student = _followed_student(request, student_id)
        skill = get_object_or_404(Skill, pk=skill_id)
        logs = (
            LogAnswer.objects.filter(student=student, skill=skill)
            .select_related('chunk', 'error_detail').order_by('timestamp', 'id')
        )
        rows = []
        for log in logs:
            chunk = log.chunk
            option = answer_engine.selected_option(chunk, log.answer)
            feedback = None
            if not log.is_correct and log.error_type:
                feedback = answer_engine.answer_feedback(skill, log.error_type, option, log.error_detail)['message']
            rows.append({
                'id': log.id,
                'timestamp': log.timestamp,
                'chunk': {'id': chunk.id, 'code': chunk.code, 'content': chunk.content, 'title': chunk.title},
                'options': [
                    (o.get('text') if isinstance(o, dict) else o) for o in (chunk.options or [])
                ],
                'answer': log.answer,
                'selected_option': (option or {}).get('text') if option else None,
                'correct_answer': chunk.correct_answer,
                'is_correct': log.is_correct,
                'error_type': log.error_type,
                'error_source': log.error_source or None,
                'feedback': feedback,
                'time_taken': log.time_taken,
                'context': (
                    'intervention' if log.intervention_id
                    else 'group' if log.exercise_group_id else 'free'
                ),
            })
        return Response({'student_id': student.id, 'skill': teacher_svc.skill_ref(skill), 'answers': rows})


def classroom_overview(students, teacher=None, days=14):
    """
    3.2 ب « صورة القسم » : skills où le plus d'élèves de la classe sont en
    difficulté (essayées ces `days` derniers jours, non maîtrisées), avec
    l'erreur dominante de la classe, et répartition des types d'erreur.
    """
    student_ids = list(students.values_list('pk', flat=True))
    since = timezone.now() - timedelta(days=days)
    logs = LogAnswer.objects.filter(student_id__in=student_ids, timestamp__gte=since)
    tried = {}
    for skill_id, student_id in logs.values_list('skill_id', 'student_id').distinct():
        tried.setdefault(skill_id, set()).add(student_id)
    mastered = set(
        StudentProgress.objects.filter(
            student_id__in=student_ids, skill_id__in=tried.keys(), status=StudentProgress.Status.MASTERED,
        ).values_list('skill_id', 'student_id')
    )
    errors_by_skill = {}
    for skill_id, error_type, n in (
        logs.filter(is_correct=False).values('skill_id', 'error_type').annotate(n=Count('id'))
        .values_list('skill_id', 'error_type', 'n')
    ):
        errors_by_skill.setdefault(skill_id, {})[error_type] = n
    skills = {sk.id: sk for sk in Skill.objects.filter(pk__in=tried.keys())}
    rows = []
    for skill_id, who in tried.items():
        not_mastered = sum(1 for sid in who if (skill_id, sid) not in mastered)
        if not not_mastered:
            continue
        errors = errors_by_skill.get(skill_id, {})
        dominant = max(errors, key=errors.get) if errors else None
        rows.append({
            'skill': teacher_svc.skill_ref(skills[skill_id]),
            'students_tried': len(who),
            'students_not_mastered': not_mastered,
            'dominant_error_type': dominant,
            'errors': errors,
        })
    rows.sort(key=lambda r: (-r['students_not_mastered'], r['skill']['code']))
    distribution = {c.value: 0 for c in ErrorCategory}
    for error_type, n in logs.filter(is_correct=False).values('error_type').annotate(n=Count('id')).values_list('error_type', 'n'):
        if error_type in distribution:
            distribution[error_type] = n
    return {
        'period_days': days,
        'class_size': len(student_ids),
        'struggling_skills': rows[:10],
        'error_distribution': distribution,
        'open_alerts': (
            TeacherAlert.objects.filter(teacher=teacher, student_id__in=student_ids, status=TeacherAlert.Status.OPEN).count()
            if teacher is not None else None
        ),
    }


class ClassDashboardView(APIView):
    """
    GET /api/analytics/class-dashboard/?level=<id>

    Équivalent de la requête agrégée de l'Étape 12 : pour chaque
    étudiant, nombre de skills commencées, nombre de skills maîtrisées,
    mastery moyen, dernière activité.
    """
    permission_classes = [IsTeacherOrAdmin]

    def get(self, request):
        rows = students_progress_rows(level_id=request.query_params.get('level'), students=visible_students(request))
        serializer = ClassDashboardRowSerializer(rows, many=True)
        return Response(serializer.data)


class StudentErrorAnalysisView(APIView):
    """
    GET /api/analytics/students/<student_id>/error-analysis/?days=7

    Équivalent de la requête de l'Étape 13 : erreurs récentes d'un
    étudiant, groupées par skill / catégorie / détail d'erreur.
    """
    permission_classes = [IsTeacherOrAdmin]

    def get(self, request, student_id):
        student = _followed_student(request, student_id)

        days = int(request.query_params.get('days', 7))
        since = timezone.now() - timedelta(days=days)

        qs = (
            LogAnswer.objects
            .filter(student=student, is_correct=False, timestamp__gte=since)
            .values(
                'skill__name',
                'error_type',
                'error_detail__code',
                'error_detail__root_cause',
                'error_detail__severity_level',
            )
            .annotate(occurrences=Count('id'))
            .order_by('-occurrences')
        )

        rows = [
            {
                'skill_name': r['skill__name'],
                'error_category': r['error_type'],
                'error_code': r['error_detail__code'],
                'root_cause': r['error_detail__root_cause'],
                'severity_level': r['error_detail__severity_level'],
                'occurrences': r['occurrences'],
            }
            for r in qs
        ]
        serializer = StudentErrorAnalysisRowSerializer(rows, many=True)
        return Response(serializer.data)


class ReportsOverviewView(APIView):
    """
    GET /api/analytics/reports/

    Rapport global du système, réservé aux administrateurs : effectifs,
    contenu publié et progression moyenne.
    """
    permission_classes = [IsAdminOrRegionalAdmin]

    def get(self, request):
        data = {
            'total_users': User.objects.count(),
            'total_students': User.objects.filter(role=User.Role.STUDENT).count(),
            'total_teachers': User.objects.filter(role=User.Role.TEACHER).count(),
            'total_units': Unit.objects.count(),
            'published_units': Unit.objects.filter(is_published=True).count(),
            'total_skills': Skill.objects.count(),
            'total_attempts': LogAnswer.objects.count(),
            'correct_attempts': LogAnswer.objects.filter(is_correct=True).count(),
            'mastered_skills_count': StudentProgress.objects.filter(
                status=StudentProgress.Status.MASTERED
            ).count(),
            'overall_average_mastery': (
                StudentProgress.objects.aggregate(avg=Avg('mastery'))['avg'] or 0.0
            ),
            'incomplete_skills': _incomplete_skills().count(),
        }
        return Response(ReportsOverviewSerializer(data).data)


class ReportsUsageView(APIView):
    """
    GET /api/analytics/reports/usage/?days=7

    Statistiques d'usage sur une fenêtre glissante, réservé aux
    administrateurs.
    """
    permission_classes = [IsAdminOrRegionalAdmin]

    def get(self, request):
        days = int(request.query_params.get('days', 7))
        since = timezone.now() - timedelta(days=days)

        period_logs = LogAnswer.objects.filter(timestamp__gte=since)
        total_attempts = period_logs.count()
        active_students = period_logs.values('student').distinct().count()

        data = {
            'period_days': days,
            'new_registrations': User.objects.filter(date_joined__gte=since).count(),
            'active_students': active_students,
            'active_users_by_login': User.objects.filter(last_login__gte=since).count(),
            'total_attempts': total_attempts,
            'correct_attempts': period_logs.filter(is_correct=True).count(),
            'average_attempts_per_active_student': (
                round(total_attempts / active_students, 2) if active_students else 0.0
            ),
            'daily': _daily_activity(period_logs, days),
        }
        return Response(ReportsUsageSerializer(data).data)


class TeacherDashboardOverviewView(APIView):
    """
    GET /api/analytics/teacher-dashboard/
    GET /api/analytics/teacher-dashboard/overview/?level=<id>

    Vue d'ensemble pour l'enseignant : effectifs, activité récente et
    progression moyenne, filtrable par niveau.
    """
    permission_classes = [IsTeacherOrAdmin]

    def get(self, request):
        students = visible_students(request)
        level_id = request.query_params.get('level')
        if level_id:
            students = students.filter(student_profile__level_id=level_id)

        since = timezone.now() - timedelta(days=7)
        progress_qs = StudentProgress.objects.filter(student__in=students)

        data = {
            'total_students': students.count(),
            'active_students_7d': (
                LogAnswer.objects.filter(student__in=students, timestamp__gte=since)
                .values('student').distinct().count()
            ),
            'average_mastery': progress_qs.aggregate(avg=Avg('mastery'))['avg'] or 0.0,
            'mastered_skills_total': progress_qs.filter(
                status=StudentProgress.Status.MASTERED
            ).count(),
            'attempts_7d': LogAnswer.objects.filter(
                student__in=students, timestamp__gte=since
            ).count(),
        }
        return Response(TeacherDashboardOverviewSerializer(data).data)


class TeacherDashboardStudentsProgressView(APIView):
    """
    GET /api/analytics/teacher-dashboard/students-progress/?level=<id>

    Même contenu que class-dashboard, exposé sous l'espace de noms
    teacher-dashboard pour le frontend enseignant.
    """
    permission_classes = [IsTeacherOrAdmin]

    def get(self, request):
        rows = students_progress_rows(level_id=request.query_params.get('level'), students=visible_students(request))
        return Response(ClassDashboardRowSerializer(rows, many=True).data)


class TeacherDashboardUnitsPerformanceView(APIView):
    """
    GET /api/analytics/teacher-dashboard/units-performance/?subject=<id>

    Pour chaque unité : nombre de skills, tentatives et mastery moyen des
    étudiants sur les skills qui la composent.
    """
    permission_classes = [IsTeacherOrAdmin]

    def get(self, request):
        units = Unit.objects.select_related('subject').all()
        if request.user.role == User.Role.TEACHER:
            # Ses unités, et les unités communes (sans classe) des niveaux de ses
            # classes (celles que ses élèves voient) ; pas les unités réservées à d'autres classes.
            levels = request.user.teaching_classrooms.values('level_id')
            units = units.filter(
                Q(created_by=request.user) | (Q(classrooms__isnull=True) & Q(subject__level_id__in=levels))
            ).distinct()
        subject_id = request.query_params.get('subject')
        if subject_id:
            units = units.filter(subject_id=subject_id)

        students = visible_students(request)
        rows = []
        for unit in units:
            skill_ids = list(
                Skill.objects.filter(goal__lesson__unit=unit).values_list('id', flat=True)
            )
            progress_qs = StudentProgress.objects.filter(skill_id__in=skill_ids, student__in=students)
            rows.append({
                'unit_id': unit.id,
                'unit_code': unit.code,
                'unit_title': unit.title,
                'skills_count': len(skill_ids),
                'average_mastery': progress_qs.aggregate(avg=Avg('mastery'))['avg'] or 0.0,
                'students_mastered': progress_qs.filter(
                    status=StudentProgress.Status.MASTERED
                ).values('student').distinct().count(),
                'attempts_count': LogAnswer.objects.filter(skill_id__in=skill_ids, student__in=students).count(),
            })

        return Response(UnitPerformanceRowSerializer(rows, many=True).data)


class StudentSummaryView(APIView):
    """
    GET /api/analytics/students/<student_id>/summary/

    Écran T11 : indicateurs d'un étudiant (الإتقان · مهارات بدأها ·
    محاولات · نسبة الخطأ الإهمالي) et erreurs par catégorie. Le détail des
    erreurs les plus fréquentes est servi par error-analysis.
    """
    permission_classes = [IsTeacherOrAdmin]

    def get(self, request, student_id):
        student = _followed_student(request, student_id)
        progress_qs = StudentProgress.objects.filter(student=student)
        logs = LogAnswer.objects.filter(student=student)
        wrong = logs.filter(is_correct=False)

        errors = {c.value: 0 for c in ErrorCategory}
        for row in wrong.values('error_type').annotate(n=Count('id')):
            if row['error_type'] in errors:
                errors[row['error_type']] = row['n']
        total_errors = sum(errors.values())

        return Response({
            'student_id': student.id,
            'username': student.username,
            'first_name': student.first_name,
            'last_name': student.last_name,
            'wilaya_name': student.wilaya.name if student.wilaya else None,
            'average_mastery': float(progress_qs.aggregate(avg=Avg('mastery'))['avg'] or 0.0),
            'skills_started': progress_qs.filter(attempts__gt=0).count(),
            'skills_mastered': progress_qs.filter(status=StudentProgress.Status.MASTERED).count(),
            'attempts': logs.count(),
            'correct_attempts': logs.filter(is_correct=True).count(),
            'careless_ratio': round(errors[ErrorCategory.CARELESS] / total_errors, 2) if total_errors else 0.0,
            'errors_by_category': errors,
            'last_active': progress_qs.aggregate(last=Max('last_activity'))['last'],
        })


class ReportsAttentionView(APIView):
    """
    GET /api/analytics/reports/attention/

    Bloc "يحتاج انتباهًا" du tableau de bord admin : contenu qui empêche
    la publication (leçon sans goal, skill sans assez de chunks, unité non
    publiée).
    """
    permission_classes = [IsAdminOrRegionalAdmin]

    def get(self, request):
        items = []

        lessons = Lesson.objects.select_related('unit').annotate(
            n_conceptual=Count('goals', filter=Q(goals__goal_type=Goal.GoalType.CONCEPTUAL)),
            n_operational=Count('goals', filter=Q(goals__goal_type=Goal.GoalType.OPERATIONAL)),
        ).filter(Q(n_conceptual=0) | Q(n_operational=0))
        for lesson in lessons[:10]:
            items.append({
                'kind': 'lesson_missing_goal',
                'code': lesson.code,
                'missing': (
                    Goal.GoalType.OPERATIONAL if lesson.n_conceptual else Goal.GoalType.CONCEPTUAL
                ),
                'unit_id': lesson.unit_id,
                'lesson_id': lesson.id,
            })

        for skill in _incomplete_skills().select_related('goal__lesson')[:10]:
            items.append({
                'kind': 'skill_incomplete_chunks',
                'code': skill.code,
                'practice': skill.n_practice,
                'rule': skill.n_rule,
                'example': skill.n_example,
                'unit_id': skill.goal.lesson.unit_id,
                'lesson_id': skill.goal.lesson_id,
            })

        for unit in Unit.objects.filter(is_published=False)[:10]:
            items.append({'kind': 'unit_unpublished', 'code': unit.code, 'unit_id': unit.id})

        return Response(items)


class ReportsByWilayaView(APIView):
    """
    GET /api/analytics/reports/by-wilaya/

    Écran A7 "متوسط الإتقان حسب الولاية" : mastery moyen et effectif des
    étudiants par wilaya.
    """
    permission_classes = [IsAdminOrRegionalAdmin]

    def get(self, request):
        rows = []
        for wilaya in Wilaya.objects.all():
            students = User.objects.filter(role=User.Role.STUDENT, wilaya=wilaya)
            avg = StudentProgress.objects.filter(student__in=students).aggregate(avg=Avg('mastery'))['avg']
            rows.append({
                'wilaya_id': wilaya.id,
                'wilaya_name': wilaya.name,
                'students': students.count(),
                'average_mastery': float(avg) if avg is not None else None,
            })
        rows.sort(key=lambda r: (r['average_mastery'] is None, -(r['average_mastery'] or 0)))
        return Response(rows)
