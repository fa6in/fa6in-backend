from django.urls import reverse
from rest_framework.test import APITestCase

from curriculum.models import Level, Stage
from .models import TeacherProfile, User


class TeacherLevelsTests(APITestCase):
    """Un enseignant peut enseigner un ou plusieurs niveaux (TeacherProfile.levels)."""

    def setUp(self):
        stage = Stage.objects.create(name='الابتدائي', code='PRIM', order_index=1)
        self.l4 = Level.objects.create(stage=stage, name='الرابعة', code='PRIM-4', order_index=4)
        self.l5 = Level.objects.create(stage=stage, name='الخامسة', code='PRIM-5', order_index=5)

    def test_register_teacher_with_several_levels(self):
        r = self.client.post(reverse('register'), {
            'username': 'prof1', 'email': 'prof1@example.com', 'password': 'Xy7!pass-long',
            'password_confirm': 'Xy7!pass-long', 'role': 'teacher', 'levels': [self.l4.id, self.l5.id],
        }, format='json')
        self.assertEqual(r.status_code, 201, r.data)
        profile = TeacherProfile.objects.get(user__username='prof1')
        self.assertEqual(set(profile.levels.values_list('id', flat=True)), {self.l4.id, self.l5.id})
        self.assertEqual({lv['name'] for lv in r.data['user']['teacher_profile']['levels_detail']}, {'الرابعة', 'الخامسة'})

    def test_teacher_updates_own_levels(self):
        teacher = User.objects.create_user(username='prof2', password='x', role=User.Role.TEACHER)
        profile = TeacherProfile.objects.create(user=teacher)
        self.client.force_authenticate(teacher)
        url = reverse('teacher-profile-detail', kwargs={'pk': profile.id})
        r = self.client.patch(url, {'levels': [self.l5.id]}, format='json')
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(r.data['levels'], [self.l5.id])

    def test_admin_sets_teacher_levels(self):
        admin = User.objects.create_user(username='boss', email='boss@example.com', password='x', role=User.Role.ADMIN)
        teacher = User.objects.create_user(username='prof3', email='prof3@example.com', password='x', role=User.Role.TEACHER)
        self.client.force_authenticate(admin)
        r = self.client.patch(f'/api/auth/users/{teacher.id}/', {'levels': [self.l4.id, self.l5.id]}, format='json')
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(len(r.data['teacher_profile']['levels']), 2)


class TeacherStudentsAndClassroomRulesTests(APITestCase):
    """
    L'enseignant crée ses élèves ; un élève n'a qu'une classe et prend la
    wilaya et le niveau de sa classe ; transfert entre ses classes, ou par l'admin.
    """

    def setUp(self):
        from .models import Classroom, Wilaya
        stage = Stage.objects.create(name='الابتدائي', code='PRIM', order_index=1)
        self.l4 = Level.objects.create(stage=stage, name='الرابعة', code='PRIM-4', order_index=4)
        self.l5 = Level.objects.create(stage=stage, name='الخامسة', code='PRIM-5', order_index=5)
        self.nkc = Wilaya.objects.create(code=1, name='نواكشوط')
        self.nouadhibou = Wilaya.objects.create(code=2, name='نواذيبو')
        mk = lambda name, role: User.objects.create_user(username=name, email=f'{name}@x.mr', password='x', role=role)
        self.teacher = mk('sarah', User.Role.TEACHER)
        self.other_teacher = mk('salem', User.Role.TEACHER)
        self.admin = mk('boss', User.Role.ADMIN)
        self.a5 = Classroom.objects.create(name='5A', level=self.l5, wilaya=self.nkc, school='مدرسة النور')
        self.b4 = Classroom.objects.create(name='4B', level=self.l4, wilaya=self.nkc)
        self.c5 = Classroom.objects.create(name='5C', level=self.l5, wilaya=self.nouadhibou)
        self.a5.teachers.add(self.teacher)
        self.b4.teachers.add(self.teacher)
        self.c5.teachers.add(self.other_teacher)

    def create(self, classroom, rows, **extra):
        body = {'stage': classroom.level.stage_id, 'level': classroom.level_id, 'students': rows, **extra}
        return self.client.post(reverse('classroom-create-students', kwargs={'pk': classroom.id}),
                                body, format='json')

    def test_create_students_requires_stage_and_level_of_the_class(self):
        self.client.force_authenticate(self.teacher)
        row = [{'first_name': 'x', 'username': 'lv1', 'password': 'Ecole-2026!'}]
        url = reverse('classroom-create-students', kwargs={'pk': self.a5.id})
        # Étape et niveau obligatoires.
        r = self.client.post(url, {'students': row}, format='json')
        self.assertEqual(r.status_code, 400)
        self.assertIn('stage', r.data)
        self.assertIn('level', r.data)
        # Niveau d'une autre étape.
        other_stage = Stage.objects.create(name='الإعدادي', code='COL', order_index=2)
        col1 = Level.objects.create(stage=other_stage, name='الأولى إعدادي', code='COL-1', order_index=1)
        r = self.create(self.a5, row, level=col1.id)
        self.assertEqual(r.status_code, 400)
        self.assertIn("étape", str(r.data['level']))
        # Niveau de la bonne étape mais pas celui de la classe.
        r = self.create(self.a5, row, level=self.l4.id)
        self.assertEqual(r.status_code, 400)
        self.assertIn("classe", str(r.data['level']))
        self.assertFalse(User.objects.filter(username='lv1').exists())
        # Bon couple : créé, niveau et étape dans la réponse.
        r = self.create(self.a5, row)
        self.assertEqual(r.status_code, 201, r.data)
        self.assertEqual((r.data['created'][0]['level'], r.data['created'][0]['stage']),
                         (self.l5.id, self.l5.stage_id))
        self.assertEqual(r.data['classroom']['stage_name'], 'الابتدائي')

    def test_teacher_creates_students_in_class_wilaya_and_level(self):
        self.client.force_authenticate(self.teacher)
        r = self.create(self.a5, [
            {'first_name': 'فاطمة', 'username': 'fatma1', 'password': 'Ecole-2026!'},
            {'first_name': 'أحمد', 'username': 'ahmed1', 'password': 'Ecole-2026!', 'email': 'ahmed1@mail.mr'},
        ])
        self.assertEqual(r.status_code, 201, r.data)
        fatma = User.objects.get(username='fatma1')
        self.assertEqual((fatma.role, fatma.wilaya_id, fatma.school), ('student', self.nkc.id, 'مدرسة النور'))
        self.assertEqual(fatma.email, 'fatma1@eleves.fatin.local')
        self.assertEqual(fatma.student_profile.level_id, self.l5.id)
        self.assertEqual(list(fatma.classrooms.values_list('name', flat=True)), ['5A'])
        self.assertTrue(fatma.check_password('Ecole-2026!'))

        # Tout ou rien : un nom déjà pris -> 400 et aucun compte créé.
        r = self.create(self.a5, [{'first_name': 'x', 'username': 'new1', 'password': 'Ecole-2026!'},
                                  {'first_name': 'y', 'username': 'fatma1', 'password': 'Ecole-2026!'}])
        self.assertEqual(r.status_code, 400)
        self.assertFalse(User.objects.filter(username='new1').exists())
        # Pas dans la classe d'un autre enseignant.
        self.assertEqual(self.create(self.c5, [{'first_name': 'z', 'username': 'z1', 'password': 'Ecole-2026!'}]).status_code, 404)

    def test_one_classroom_transfer_between_own_classes_or_by_admin(self):
        self.client.force_authenticate(self.teacher)
        self.create(self.a5, [{'first_name': 'فاطمة', 'username': 'fatma1', 'password': 'Ecole-2026!'}])
        fatma = User.objects.get(username='fatma1')

        # Transfert entre ses classes : quitte 5A, prend le niveau de 4B.
        r = self.client.post(reverse('classroom-add-students', kwargs={'pk': self.b4.id}), {'students': [fatma.id]}, format='json')
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(list(fatma.classrooms.values_list('name', flat=True)), ['4B'])
        fatma.refresh_from_db()
        self.assertEqual(fatma.student_profile.level_id, self.l4.id)

        # L'autre enseignant ne peut pas le prendre dans sa classe.
        self.client.force_authenticate(self.other_teacher)
        r = self.client.post(reverse('classroom-add-students', kwargs={'pk': self.c5.id}), {'students': [fatma.id]}, format='json')
        self.assertEqual(r.status_code, 403)

        # L'admin le transfère dans une autre wilaya : nouvelle wilaya, une seule classe.
        self.client.force_authenticate(self.admin)
        r = self.client.post(reverse('classroom-add-students', kwargs={'pk': self.c5.id}), {'students': [fatma.id]}, format='json')
        self.assertEqual(r.status_code, 200, r.data)
        fatma.refresh_from_db()
        self.assertEqual(list(fatma.classrooms.values_list('name', flat=True)), ['5C'])
        self.assertEqual((fatma.wilaya_id, fatma.student_profile.level_id), (self.nouadhibou.id, self.l5.id))

        # Sa wilaya ne se change pas à part : il faut changer de classe.
        r = self.client.patch(f'/api/auth/users/{fatma.id}/', {'wilaya': self.nkc.id}, format='json')
        self.assertEqual(r.status_code, 400)
        self.assertIn('wilaya', r.data)

    def test_admin_m2m_also_keeps_one_classroom(self):
        student = User.objects.create_user(username='s1', email='s1@x.mr', password='x', role=User.Role.STUDENT)
        self.a5.students.add(student)
        self.c5.students.add(student)  # ex. depuis l'admin Django
        self.assertEqual(list(student.classrooms.values_list('name', flat=True)), ['5C'])
        student.refresh_from_db()
        self.assertEqual(student.wilaya_id, self.nouadhibou.id)

    def test_one_teacher_per_classroom(self):
        from django.core.exceptions import ValidationError
        from .admin import ClassroomAdminForm
        # Ni par le code, ni par l'API, ni par l'admin : un seul enseignant.
        from django.db import transaction
        with self.assertRaises(ValidationError), transaction.atomic():
            self.a5.teachers.add(self.other_teacher)
        with self.assertRaises(ValidationError), transaction.atomic():
            self.other_teacher.teaching_classrooms.add(self.a5)
        self.assertEqual(list(self.a5.teachers.values_list('username', flat=True)), ['sarah'])

        self.client.force_authenticate(self.admin)
        r = self.client.patch(f'/api/auth/classrooms/{self.a5.id}/',
                              {'teachers': [self.teacher.id, self.other_teacher.id]}, format='json')
        self.assertEqual(r.status_code, 400)
        r = self.client.patch(f'/api/auth/classrooms/{self.a5.id}/', {'teachers': [self.other_teacher.id]}, format='json')
        self.assertEqual(r.status_code, 200, r.data)  # changer d'enseignant : possible

        form = ClassroomAdminForm(data={'name': '5A', 'level': self.l5.id, 'is_active': True,
                                        'teachers': [self.teacher.id, self.other_teacher.id]}, instance=self.a5)
        self.assertFalse(form.is_valid())
        self.assertIn('teachers', form.errors)

        # Un élève a donc un seul enseignant.
        from .models import students_of_teacher
        student = User.objects.create_user(username='s9', email='s9@x.mr', password='x', role=User.Role.STUDENT)
        self.b4.students.add(student)
        self.a5.students.add(student)
        teachers = User.objects.filter(teaching_classrooms__students=student).distinct()
        self.assertEqual(list(teachers.values_list('username', flat=True)), ['salem'])
        self.assertNotIn(student, students_of_teacher(self.teacher))


class TeacherCreatesOwnClassroomTests(APITestCase):
    """L'enseignant crée, modifie et supprime sa propre classe."""

    def setUp(self):
        from .models import Wilaya
        stage = Stage.objects.create(name='الابتدائي', code='PRIM', order_index=1)
        self.l4 = Level.objects.create(stage=stage, name='الرابعة', code='PRIM-4', order_index=4)
        self.l5 = Level.objects.create(stage=stage, name='الخامسة', code='PRIM-5', order_index=5)
        self.atar = Wilaya.objects.create(code=3, name='أطار')
        self.teacher = User.objects.create_user(username='sarah', email='sarah@x.mr', password='x',
                                                role=User.Role.TEACHER, wilaya=self.atar, school='مدرسة النور')
        self.other = User.objects.create_user(username='salem', email='salem@x.mr', password='x',
                                              role=User.Role.TEACHER)
        self.url = reverse('classroom-list')

    def create(self, **body):
        self.client.force_authenticate(self.teacher)
        return self.client.post(self.url, {'name': '5A', 'level': self.l5.id, **body}, format='json')

    def test_teacher_creates_class_and_is_its_only_teacher(self):
        r = self.create(teachers=[self.other.id], wilaya=None)
        self.assertEqual(r.status_code, 201, r.data)
        from .models import Classroom
        classroom = Classroom.objects.get(pk=r.data['id'])
        # Seul enseignant (teachers envoyé ignoré), wilaya et école de l'enseignant.
        self.assertEqual(list(classroom.teachers.all()), [self.teacher])
        self.assertEqual((classroom.wilaya, classroom.school), (self.atar, 'مدرسة النور'))
        self.assertEqual((r.data['stage_name'], r.data['level_name']), ('الابتدائي', 'الخامسة'))
        # Le niveau rejoint ses niveaux enseignés ; la classe apparaît dans sa liste.
        self.assertIn(self.l5, self.teacher.teacher_profile.levels.all())
        rows = self.client.get(self.url).data
        rows = rows['results'] if isinstance(rows, dict) else rows
        self.assertEqual([row['id'] for row in rows], [classroom.id])
        # Il peut y créer ses élèves tout de suite.
        r = self.client.post(reverse('classroom-create-students', kwargs={'pk': classroom.id}), {
            'stage': self.l5.stage_id, 'level': self.l5.id,
            'students': [{'first_name': 'علي', 'username': 'ali5a', 'password': 'Ecole-2026!'}],
        }, format='json')
        self.assertEqual(r.status_code, 201, r.data)
        self.assertEqual(User.objects.get(username='ali5a').wilaya, self.atar)
        # L'autre enseignant ne la voit pas.
        self.client.force_authenticate(self.other)
        self.assertEqual(self.client.get(reverse('classroom-detail', kwargs={'pk': classroom.id})).status_code, 404)

    def test_rules_on_name_and_levels(self):
        self.assertEqual(self.create().status_code, 201)
        r = self.create(name=' 5a ')
        self.assertEqual(r.status_code, 400)
        self.assertIn('déjà une classe', str(r.data['name']))
        self.assertEqual(self.create(name='').status_code, 400)
        # Ses niveaux sont [5e] : il peut quand même ouvrir une classe de 4e,
        # et la 4e rejoint alors ses niveaux enseignés.
        self.assertEqual(self.create(name='4A', level=self.l4.id).status_code, 201)
        self.assertEqual(set(self.teacher.teacher_profile.levels.all()), {self.l4, self.l5})
        # Il peut lire toutes les étapes et tous les niveaux pour choisir.
        stages = self.client.get(reverse('stage-list')).data
        levels = self.client.get(reverse('level-list')).data
        stages = stages['results'] if isinstance(stages, dict) else stages
        levels = levels['results'] if isinstance(levels, dict) else levels
        self.assertEqual([row['code'] for row in stages], ['PRIM'])
        self.assertEqual([row['code'] for row in levels], ['PRIM-4', 'PRIM-5'])

    def test_update_and_delete_own_class(self):
        from .models import Classroom
        classroom_id = self.create().data['id']
        detail = reverse('classroom-detail', kwargs={'pk': classroom_id})
        r = self.client.patch(detail, {'name': '5A bis', 'school': 'مدرسة الأمل', 'level': self.l4.id}, format='json')
        self.assertEqual(r.status_code, 200, r.data)
        self.assertIn(self.l4, self.teacher.teacher_profile.levels.all())
        self.assertEqual((r.data['name'], r.data['school'], r.data['level']), ('5A bis', 'مدرسة الأمل', self.l4.id))

        # Avec un élève : niveau figé et suppression refusée.
        student = User.objects.create_user(username='s1', email='s1@x.mr', password='x', role=User.Role.STUDENT)
        Classroom.objects.get(pk=classroom_id).students.add(student)
        r = self.client.patch(detail, {'level': self.l5.id}, format='json')
        self.assertEqual(r.status_code, 400)
        self.assertIn('a des élèves', str(r.data['level']))
        r = self.client.delete(detail)
        self.assertEqual(r.status_code, 400)
        self.assertTrue(Classroom.objects.filter(pk=classroom_id).exists())

        # Vide : suppression acceptée. La classe d'un autre enseignant : 404.
        Classroom.objects.get(pk=classroom_id).students.remove(student)
        self.assertEqual(self.client.delete(detail).status_code, 204)
        foreign = Classroom.objects.create(name='X', level=self.l5)
        foreign.teachers.add(self.other)
        self.assertEqual(self.client.delete(reverse('classroom-detail', kwargs={'pk': foreign.id})).status_code, 404)
