"""
Prépare la base de TEST (copie) pour tester les mises à jour :
comptes, classe, lien de prérequis. Relançable : réinitialise ses propres données.

    python scripts/manual_test/seed.py
"""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
os.environ['DJANGO_SETTINGS_MODULE'] = 'scripts.manual_test.settings_test'

import django  # noqa: E402
django.setup()

from django.db.models import Count, Q  # noqa: E402
from assessment import path as student_path  # noqa: E402
from assessment.models import (  # noqa: E402
    CatchUpPlan, ExerciseGroup, Intervention, LearningTrace, LogAnswer, PrerequisiteReturn, StudentProgress,
    SkillCertification, TeacherAlert,
)
from curriculum.models import Level  # noqa: E402
from skills.models import Prerequisite, Skill  # noqa: E402
from users.models import Classroom, StudentProfile, User  # noqa: E402

PASSWORD = 'Test1234!'
PREFIX = 'TEST-'


def user(username, role, level=None):
    u = User.objects.filter(username=username).first()
    if u is None:
        u = User.objects.create_user(username=username, email=f'{username}@fatin.test',
                                     password=PASSWORD, role=role, first_name=username)
    else:
        u.set_password(PASSWORD)
        u.role = role
        u.save()
    if role == User.Role.STUDENT:
        StudentProfile.objects.update_or_create(user=u, defaults={'level': level})
    return u


def reset_student(u):
    """Efface l'historique d'apprentissage d'un compte de test (jamais d'un vrai élève)."""
    assert u.username.startswith('eleve_test'), u.username
    LearningTrace.objects.filter(student=u).delete()
    PrerequisiteReturn.objects.filter(student=u).delete()
    Intervention.objects.filter(student=u).delete()
    StudentProgress.objects.filter(student=u).delete()
    ExerciseGroup.objects.filter(student=u).delete()
    CatchUpPlan.objects.filter(student=u).delete()  # avec ses CatchUpItem
    SkillCertification.objects.filter(student=u).delete()
    TeacherAlert.objects.filter(student=u).delete()
    LogAnswer.objects.filter(student=u)._raw_delete(LogAnswer.objects.db)  # append-only : contourné pour les comptes de test


def main():
    level = (Level.objects.filter(subjects__units__lessons__is_published=True)
             .annotate(n=Count('subjects__units__lessons')).order_by('-n').first())
    assert level, "Aucun niveau avec des leçons publiées dans la base."

    students = [user('eleve_test1', User.Role.STUDENT, level), user('eleve_test2', User.Role.STUDENT, level)]
    for s in students:
        reset_student(s)
    teacher = user('prof_test', User.Role.TEACHER)
    other = user('prof_autre', User.Role.TEACHER)

    classroom, _ = Classroom.objects.update_or_create(
        name=f'{PREFIX}1A', defaults={'level': level, 'school': 'مدرسة الاختبار', 'is_active': True, 'current_week': None},
    )
    classroom.teachers.set([teacher])
    classroom.students.set(students)

    # Skills ouvertes pour un élève neuf, avec règle, exemple et assez d'exercices corrigeables.
    subject = student_path.student_subjects(students[0]).first()
    path = student_path.build_subject_path(students[0], subject)
    candidates = []
    for _u, _l, entry in student_path.iter_skills(path):
        if entry['status'] not in ('available', 'in_progress'):
            continue
        sk = Skill.objects.annotate(
            n_ok=Count('chunks', filter=Q(chunks__chunk_type='practice') & ~Q(chunks__correct_answer='')
                       & Q(chunks__correct_answer__isnull=False)),
            n_all=Count('chunks', filter=Q(chunks__chunk_type='practice')),
        ).get(pk=entry['skill'].id)
        if sk.n_ok >= 6 and sk.n_ok == sk.n_all:
            candidates.append(sk)
    candidates.sort(key=lambda s: -s.n_ok)
    assert len(candidates) >= 4, f"Pas assez de skills ouvertes avec >= 6 exercices ({len(candidates)})."
    skill_a, skill_b, skill_c, skill_d = candidates[:4]

    Prerequisite.objects.filter(skill=skill_a).delete()
    Prerequisite.objects.create(skill=skill_a, prerequisite=skill_b)

    out = {
        'level': level.name, 'subject': subject.name, 'classroom': classroom.id,
        'teacher': teacher.id, 'other_teacher': other.id,
        'student1': students[0].id, 'student2': students[1].id,
        'skill_a': skill_a.id, 'skill_b': skill_b.id, 'skill_c': skill_c.id, 'skill_d': skill_d.id,
    }
    Path(__file__).with_name('seed_ids.json').write_text(__import__('json').dumps(out, ensure_ascii=False, indent=2))
    print("Base de test prête (mot de passe de tous les comptes : %s)" % PASSWORD)
    print(f"  Classe  : {classroom.name} (id {classroom.id}) — niveau {level.name}, matière {subject.name}")
    print(f"  prof_test (id {teacher.id}) : enseignant de la classe | prof_autre (id {other.id}) : sans classe")
    print(f"  eleve_test1 (id {students[0].id}), eleve_test2 (id {students[1].id})")
    print(f"  Skill A {skill_a.code} (id {skill_a.id}, {skill_a.n_ok} exercices) a pour prérequis B {skill_b.code} (id {skill_b.id})")
    print(f"  Skill C {skill_c.code} (id {skill_c.id}) : pour la maîtrise + confirmation")
    print(f"  Skill D {skill_d.code} (id {skill_d.id}) : pour « erreurs sans tout rater »")


if __name__ == '__main__':
    main()
