"""
curriculum/tests.py

Scenario riche couvrant la hierarchie pedagogique complete :
Stage -> Level -> Subject -> Unit -> Lesson -> Goal.

L'authentification (login/JWT) n'est pas testee ici : on utilise
force_authenticate pour se placer directement dans la peau d'un
enseignant ou d'un etudiant.
"""

from django.core.exceptions import ValidationError
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

from users.models import User
from .models import Stage, Level, Subject, Unit, Lesson, Goal


def make_user(username, role):
    return User.objects.create_user(
        username=username, email=f"{username}@fatin.test", password="pass1234", role=role,
    )


class CurriculumScenarioTestCase(APITestCase):
    """
    Scenario : Mme Zeinab (enseignante) construit la hierarchie
    Primaire -> Annee 1 -> Mathematiques -> Unite 'Fractions' -> Lecon
    'Comparer des fractions', puis Ahmed (etudiant) consulte le contenu.
    """

    def setUp(self):
        self.teacher = make_user('zeinab', User.Role.TEACHER)
        self.student = make_user('ahmed', User.Role.STUDENT)

        self.stage = Stage.objects.create(name='المرحلة الابتدائية', code='PRIM', order_index=1)
        self.level = Level.objects.create(stage=self.stage, name='السنة الأولى', code='PRIM-1', order_index=1)
        self.subject = Subject.objects.create(level=self.level, name='الرياضيات')

    def test_teacher_builds_full_hierarchy_down_to_unit(self):
        self.client.force_authenticate(self.teacher)

        unit_resp = self.client.post(reverse('unit-list'), {
            'subject': self.subject.id, 'code': 'U01', 'title': 'الكسور',
            'central_question': 'كيف نقارن الكسور؟',
        })
        self.assertEqual(unit_resp.status_code, status.HTTP_201_CREATED, unit_resp.data)
        unit_id = unit_resp.data['id']

        self.assertEqual(unit_resp.data['created_by']['id'], self.teacher.id)
        self.assertFalse(unit_resp.data['is_published'])

        lesson_resp = self.client.post(reverse('lesson-list'), {
            'unit': unit_id, 'code': 'U01-L01', 'title': 'مقارنة الكسور',
        })
        self.assertEqual(lesson_resp.status_code, status.HTTP_201_CREATED, lesson_resp.data)

    def test_teacher_creates_units_in_bulk(self):
        self.client.force_authenticate(self.teacher)
        resp = self.client.post(reverse('unit-list'), [
            {'subject': self.subject.id, 'code': 'U01', 'title': 'الكسور', 'order_index': 1},
            {'subject': self.subject.id, 'code': 'U02', 'title': 'الأعداد العشرية', 'order_index': 2},
        ], format='json')
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED, resp.data)
        self.assertEqual([u['code'] for u in resp.data], ['U01', 'U02'])
        self.assertEqual(resp.data[1]['created_by']['id'], self.teacher.id)
        self.assertEqual(Unit.objects.count(), 2)

    def test_bulk_unit_create_is_all_or_nothing(self):
        self.client.force_authenticate(self.teacher)
        # Deuxième unité invalide (titre manquant) -> rien n'est créé.
        resp = self.client.post(reverse('unit-list'), [
            {'subject': self.subject.id, 'code': 'U01', 'title': 'الكسور'},
            {'subject': self.subject.id, 'code': 'U02'},
        ], format='json')
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(resp.data[0], {})
        self.assertIn('title', resp.data[1])

        # Code en double dans la liste.
        resp = self.client.post(reverse('unit-list'), [
            {'subject': self.subject.id, 'code': 'U01', 'title': 'أ'},
            {'subject': self.subject.id, 'code': 'U01', 'title': 'ب'},
        ], format='json')
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(resp.data['duplicates'], ['U01'])

        # Liste vide.
        resp = self.client.post(reverse('unit-list'), [], format='json')
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(Unit.objects.count(), 0)

    def test_student_has_read_only_access(self):
        self.client.force_authenticate(self.student)

        list_resp = self.client.get(reverse('unit-list'))
        self.assertEqual(list_resp.status_code, status.HTTP_200_OK)

        create_resp = self.client.post(reverse('unit-list'), {
            'subject': self.subject.id, 'code': 'U99', 'title': 'Tentative interdite',
        })
        self.assertEqual(create_resp.status_code, status.HTTP_403_FORBIDDEN)

    def test_anonymous_user_is_rejected(self):
        resp = self.client.get(reverse('unit-list'))
        self.assertEqual(resp.status_code, status.HTTP_401_UNAUTHORIZED)


class LessonPublishRuleTestCase(APITestCase):
    """
    Regle metier (Partie 4, Regle 1) : une lecon ne peut etre publiee
    que si elle possede EXACTEMENT un Goal Conceptual et un Goal
    Operational - ni plus, ni moins.
    """

    def setUp(self):
        self.teacher = make_user('zeinab', User.Role.TEACHER)
        stage = Stage.objects.create(name='الابتدائية', code='PRIM', order_index=1)
        level = Level.objects.create(stage=stage, name='السنة 1', code='PRIM-1', order_index=1)
        subject = Subject.objects.create(level=level, name='الرياضيات')
        # L'enseignant est l'auteur de l'unité : il ne travaille que sur son contenu.
        unit = Unit.objects.create(subject=subject, code='U01', title='الكسور', created_by=self.teacher)
        self.lesson = Lesson.objects.create(unit=unit, code='U01-L01', title='مقارنة الكسور')
        self.client.force_authenticate(self.teacher)

    def _publish(self):
        return self.client.post(reverse('lesson-publish', args=[self.lesson.id]))

    def test_publish_rejected_when_no_goals(self):
        resp = self._publish()
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(resp.data['conceptual_count'], 0)
        self.assertEqual(resp.data['operational_count'], 0)
        self.lesson.refresh_from_db()
        self.assertFalse(self.lesson.is_published)

    def test_publish_rejected_with_only_conceptual_goal(self):
        Goal.objects.create(lesson=self.lesson, goal_type=Goal.GoalType.CONCEPTUAL, title='فهم الكسور')
        resp = self._publish()
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(resp.data['conceptual_count'], 1)
        self.assertEqual(resp.data['operational_count'], 0)

    def test_publish_rejected_when_goals_have_no_skills(self):
        Goal.objects.create(lesson=self.lesson, goal_type=Goal.GoalType.CONCEPTUAL, title='فهم الكسور')
        Goal.objects.create(lesson=self.lesson, goal_type=Goal.GoalType.OPERATIONAL, title='تطبيق الكسور')

        resp = self._publish()
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        checks = {c['key']: c['ok'] for c in resp.data['checks']}
        self.assertTrue(checks['goals'])
        self.assertFalse(checks['skill_types'])

    def test_publish_succeeds_with_exactly_one_of_each_goal(self):
        from skills.models import Skill, Chunk
        for goal_type, title in ((Goal.GoalType.CONCEPTUAL, 'فهم الكسور'), (Goal.GoalType.OPERATIONAL, 'تطبيق الكسور')):
            goal = Goal.objects.create(lesson=self.lesson, goal_type=goal_type, title=title)
            skill = Skill.objects.create(goal=goal, code=f'SK-{goal_type}', name=title, skill_type=goal_type)
            for i, chunk_type in enumerate(('rule', 'example', 'practice', 'practice')):
                Chunk.objects.create(skill=skill, code=f'CH-{goal_type}-{i}', chunk_type=chunk_type,
                                     content='...', correct_answer='1' if chunk_type == 'practice' else None)

        resp = self._publish()
        self.assertEqual(resp.status_code, status.HTTP_200_OK, resp.data)
        self.assertTrue(resp.data['is_published'])
        self.lesson.refresh_from_db()
        self.assertTrue(self.lesson.is_published)

    def test_cannot_create_two_goals_of_same_type_via_api(self):
        Goal.objects.create(lesson=self.lesson, goal_type=Goal.GoalType.CONCEPTUAL, title='فهم الكسور')

        resp = self.client.post(reverse('goal-list'), {
            'lesson': self.lesson.id, 'goal_type': Goal.GoalType.CONCEPTUAL, 'title': 'دوبلون',
        })
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(self.lesson.goals.filter(goal_type=Goal.GoalType.CONCEPTUAL).count(), 1)

    def test_model_level_clean_enforces_same_rule_on_direct_save(self):
        Goal.objects.create(lesson=self.lesson, goal_type=Goal.GoalType.CONCEPTUAL, title='فهم الكسور')
        Goal.objects.create(lesson=self.lesson, goal_type=Goal.GoalType.OPERATIONAL, title='تطبيق الكسور')
        self.lesson.is_published = True
        self.lesson.save()

        duplicate = Goal(lesson=self.lesson, goal_type=Goal.GoalType.OPERATIONAL, title='تكرار')
        with self.assertRaises(ValidationError):
            duplicate.save()


class UnitSectionsTestCase(APITestCase):
    """L'action /units/<id>/sections/ expose les lecons comme "sections"."""

    def setUp(self):
        self.teacher = make_user('zeinab', User.Role.TEACHER)
        stage = Stage.objects.create(name='الابتدائية', code='PRIM', order_index=1)
        level = Level.objects.create(stage=stage, name='السنة 1', code='PRIM-1', order_index=1)
        subject = Subject.objects.create(level=level, name='الرياضيات')
        self.unit = Unit.objects.create(subject=subject, code='U01', title='الكسور', created_by=self.teacher)
        Lesson.objects.create(unit=self.unit, code='U01-L01', title='مقارنة الكسور', order_index=1)
        Lesson.objects.create(unit=self.unit, code='U01-L02', title='جمع الكسور', order_index=2)
        self.client.force_authenticate(self.teacher)

    def test_sections_returns_lessons_in_order(self):
        resp = self.client.get(reverse('unit-sections', args=[self.unit.id]))
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(len(resp.data), 2)
        self.assertEqual(resp.data[0]['code'], 'U01-L01')
        self.assertEqual(resp.data[1]['code'], 'U01-L02')


class StageLevelExcelImportTestCase(APITestCase):
    """Import Excel des étapes et niveaux : admin seul, création / mise à jour par code, tout ou rien."""

    def setUp(self):
        self.admin = User.objects.create_user(username='boss', email='boss@x.mr', password='x', role=User.Role.ADMIN)
        self.teacher = User.objects.create_user(username='prof', email='prof@x.mr', password='x', role=User.Role.TEACHER)
        self.prim = Stage.objects.create(name='ابتدائي قديم', code='PRIM', order_index=1)
        self.url = reverse('stage-level-import')

    @staticmethod
    def workbook(stages, levels, stage_title='المراحل', level_title='السنوات', subjects=None):
        from io import BytesIO
        from django.core.files.uploadedfile import SimpleUploadedFile
        from openpyxl import Workbook

        wb = Workbook()
        ws = wb.active
        ws.title = stage_title
        for row in stages:
            ws.append(row)
        ws = wb.create_sheet(level_title)
        for row in levels:
            ws.append(row)
        if subjects is not None:
            ws = wb.create_sheet('المواد')
            for row in subjects:
                ws.append(row)
        buffer = BytesIO()
        wb.save(buffer)
        return SimpleUploadedFile('data.xlsx', buffer.getvalue(),
                                  content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')

    def valid_file(self):
        return self.workbook(
            [['الرمز (code)', 'الاسم (name)', 'الترتيب (order_index)', 'الوصف (description)'],
             ['PRIM', 'المرحلة الابتدائية', 1, ''],
             ['COL', 'المرحلة الإعدادية', 2, 'من الأولى إلى الرابعة']],
            [['رمز المرحلة', 'الرمز', 'الاسم', 'الترتيب'],
             ['PRIM', 'P1', 'السنة الأولى ابتدائي', 1],
             ['PRIM', 'P2', 'السنة الثانية ابتدائي', 2],
             ['COL', 'C1', 'السنة الأولى إعدادي', None]],
        )

    def test_only_admin(self):
        self.client.force_authenticate(self.teacher)
        self.assertEqual(self.client.post(self.url, {'file': self.valid_file()}, format='multipart').status_code, 403)
        self.assertEqual(self.client.get(reverse('stage-level-template')).status_code, 403)

    def test_dry_run_then_import_then_update(self):
        self.client.force_authenticate(self.admin)
        r = self.client.post(self.url + '?dry_run=1', {'file': self.valid_file()}, format='multipart')
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual((r.data['stages']['created'], r.data['stages']['updated']), (1, 1))
        self.assertEqual(r.data['levels']['created'], 3)
        self.assertFalse(Level.objects.exists())  # aperçu : rien d'enregistré

        r = self.client.post(self.url, {'file': self.valid_file()}, format='multipart')
        self.assertEqual(r.status_code, 200, r.data)
        self.prim.refresh_from_db()
        self.assertEqual(self.prim.name, 'المرحلة الابتدائية')  # mis à jour par son code
        self.assertEqual(Stage.objects.count(), 2)
        c1 = Level.objects.get(code='C1')
        self.assertEqual((c1.stage.code, c1.order_index), ('COL', 1))

        # Réimport identique : tout « unchanged », aucun doublon.
        r = self.client.post(self.url, {'file': self.valid_file()}, format='multipart')
        self.assertEqual((r.data['stages']['unchanged'], r.data['levels']['unchanged']), (2, 3))
        self.assertEqual(Level.objects.count(), 3)

    def test_errors_save_nothing(self):
        self.client.force_authenticate(self.admin)
        bad = self.workbook(
            [['code', 'name'], ['NEW', 'جديدة'], ['NEW', 'مكررة']],
            [['stage_code', 'code', 'name', 'order_index'],
             ['XXX', 'L1', 'سنة', 1],
             ['PRIM', '', 'بدون رمز', 1],
             ['PRIM', 'L3', 'سنة', 'abc']],
        )
        r = self.client.post(self.url, {'file': bad}, format='multipart')
        self.assertEqual(r.status_code, 400)
        found = {(e['sheet'], e['row'], e['field']) for e in r.data['errors']}
        self.assertTrue({('المراحل', 3, 'code'), ('السنوات', 2, 'stage_code'),
                         ('السنوات', 3, 'code'), ('السنوات', 4, 'order_index')} <= found, found)
        self.assertFalse(Stage.objects.filter(code='NEW').exists())

    def test_bad_file_and_template(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from io import BytesIO
        from openpyxl import load_workbook

        self.client.force_authenticate(self.admin)
        r = self.client.post(self.url, {'file': SimpleUploadedFile('x.xlsx', b'not excel')}, format='multipart')
        self.assertEqual(r.status_code, 400)
        self.assertIn('detail', r.data)
        self.assertEqual(self.client.post(self.url, {}, format='multipart').status_code, 400)

        r = self.client.get(reverse('stage-level-template'))
        self.assertEqual(r.status_code, 200)
        wb = load_workbook(BytesIO(r.content))
        self.assertEqual(wb.sheetnames, ['المراحل', 'السنوات', 'المواد'])
        self.assertEqual(wb['المراحل']['A2'].value, 'PRIM')
        # Le modèle téléchargé se réimporte tel quel.
        r = self.client.post(self.url, {'file': SimpleUploadedFile('t.xlsx', r.content)}, format='multipart')
        self.assertEqual(r.status_code, 200, r.data)

    def test_subjects_created_updated_by_level_and_name(self):
        self.client.force_authenticate(self.admin)
        p1 = Level.objects.create(stage=self.prim, name='الأولى', code='P1', order_index=1)
        math = Subject.objects.create(level=p1, name='الرياضيات', color='#3B82C4', icon='calc', is_active=True)
        file = lambda: self.workbook(
            [['code', 'name'], ['COL', 'الإعدادي']],
            [['stage_code', 'code', 'name'], ['COL', 'C1', 'الأولى إعدادي']],
            subjects=[['رمز السنة', 'الاسم', 'الوصف', 'اللون', 'الأيقونة', 'نشطة'],
                      ['P1', 'الرياضيات', 'الأعداد', '', '', 'لا'],      # mise à jour, couleur / icône gardées
                      ['C1', 'العلوم', '', 'E0A526', 'flask', None],    # niveau créé dans le même fichier
                      ['P1', 'اللغة العربية', '', '', '', 1]],
        )
        r = self.client.post(reverse('curriculum-import') + '?dry_run=1', {'file': file()}, format='multipart')
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual((r.data['subjects']['created'], r.data['subjects']['updated']), (2, 1))
        self.assertEqual(Subject.objects.count(), 1)

        r = self.client.post(reverse('curriculum-import'), {'file': file()}, format='multipart')
        self.assertEqual(r.status_code, 200, r.data)
        math.refresh_from_db()
        self.assertEqual((math.description, math.color, math.icon, math.is_active), ('الأعداد', '#3B82C4', 'calc', False))
        science = Subject.objects.get(name='العلوم')
        self.assertEqual((science.level.code, science.color, science.icon, science.is_active), ('C1', '#E0A526', 'flask', True))
        self.assertEqual(Subject.objects.get(name='اللغة العربية').color, '#1B7F5C')  # couleur par défaut

        r = self.client.post(reverse('curriculum-import'), {'file': file()}, format='multipart')
        self.assertEqual(r.data['subjects']['unchanged'], 3)
        self.assertEqual(Subject.objects.count(), 3)

    def test_subject_errors(self):
        self.client.force_authenticate(self.admin)
        Level.objects.create(stage=self.prim, name='الأولى', code='P1', order_index=1)
        bad = self.workbook(
            [['code', 'name']], [['stage_code', 'code', 'name']],
            subjects=[['level_code', 'name', 'color', 'is_active'],
                      ['ZZ', 'مادة', '', ''],
                      ['P1', 'الرياضيات', 'rouge', ''],
                      ['P1', 'العلوم', '', 'peut-être'],
                      ['P1', 'التاريخ', '', ''],
                      ['P1', 'التاريخ', '', ''],
                      ['P1', '', '', '']],
        )
        r = self.client.post(reverse('curriculum-import'), {'file': bad}, format='multipart')
        self.assertEqual(r.status_code, 400)
        found = {(e['row'], e['field']) for e in r.data['errors'] if e['sheet'] == 'المواد'}
        self.assertEqual(found, {(2, 'level_code'), (3, 'color'), (4, 'is_active'), (6, 'name'), (7, 'name')}, r.data['errors'])
        self.assertFalse(Subject.objects.exists())

    def test_export_current_data_then_reimport_unchanged(self):
        from io import BytesIO
        from django.core.files.uploadedfile import SimpleUploadedFile
        from openpyxl import load_workbook

        url = reverse('curriculum-export')
        col = Stage.objects.create(name='الإعدادي', code='COL', order_index=2)
        p2 = Level.objects.create(stage=self.prim, name='الثانية', code='P2', order_index=2)
        Level.objects.create(stage=self.prim, name='الأولى', code='P1', order_index=1)
        Level.objects.create(stage=col, name='الأولى إعدادي', code='C1', order_index=1)
        Subject.objects.create(level=p2, name='الرياضيات', color='#123456', icon='calc', is_active=False)

        # Réservé à l'administrateur.
        self.assertEqual(self.client.get(url).status_code, 401)
        self.client.force_authenticate(self.teacher)
        self.assertEqual(self.client.get(url).status_code, 403)

        self.client.force_authenticate(self.admin)
        r = self.client.get(url)
        self.assertEqual(r.status_code, 200)
        self.assertIn('attachment; filename="curriculum-', r['Content-Disposition'])
        wb = load_workbook(BytesIO(r.content))
        self.assertEqual(wb.sheetnames, ['المراحل', 'السنوات', 'المواد'])
        rows = {ws.title: [list(row) for row in ws.iter_rows(min_row=2, values_only=True)] for ws in wb.worksheets}
        self.assertEqual([r[0] for r in rows['المراحل']], ['PRIM', 'COL'])          # triées par ordre
        self.assertEqual([r[1] for r in rows['السنوات']], ['P1', 'P2', 'C1'])       # par étape puis ordre
        self.assertEqual(rows['المواد'], [['P2', 'الرياضيات', None, '#123456', 'calc', 0]])

        # Réimporté tel quel : rien ne change.
        file = SimpleUploadedFile('export.xlsx', r.content)
        imported = self.client.post(reverse('curriculum-import') + '?dry_run=1', {'file': file}, format='multipart')
        self.assertEqual(imported.status_code, 200, imported.data)
        for part in ('stages', 'levels', 'subjects'):
            self.assertEqual((imported.data[part]['created'], imported.data[part]['updated']), (0, 0), part)

    def test_export_of_empty_curriculum_has_headers_only(self):
        from io import BytesIO
        from openpyxl import load_workbook

        Stage.objects.all().delete()
        self.client.force_authenticate(self.admin)
        wb = load_workbook(BytesIO(self.client.get(reverse('curriculum-export')).content))
        # Pas de lignes d'exemple, contrairement au modèle.
        self.assertEqual([ws.max_row for ws in wb.worksheets], [1, 1, 1])


class TeacherSeesOnlyOwnContentTestCase(APITestCase):
    """
    « محتواي » : chaque enseignant ne voit et ne modifie que le contenu qu'il a
    ajouté (ses unités et tout ce qu'elles contiennent) ; l'admin voit tout.
    """

    def setUp(self):
        from skills.models import Chunk, Prerequisite, Skill

        self.sarah = make_user('sarah', User.Role.TEACHER)
        self.salem = make_user('salem', User.Role.TEACHER)
        self.admin = make_user('boss', User.Role.ADMIN)
        stage = Stage.objects.create(name='الابتدائية', code='PRIM', order_index=1)
        level = Level.objects.create(stage=stage, name='السنة 5', code='PRIM-5', order_index=5)
        self.subject = Subject.objects.create(level=level, name='الرياضيات')

        def content(teacher, code):
            unit = Unit.objects.create(subject=self.subject, code=code, title=f'وحدة {teacher.username}',
                                       created_by=teacher)
            lesson = Lesson.objects.create(unit=unit, code=f'{code}-L01', title='درس')
            goal = Goal.objects.create(lesson=lesson, goal_type='conceptual', title='هدف')
            skill = Skill.objects.create(goal=goal, code=f'SK-{code}-C01', name=f'مهارة {code}',
                                         skill_type='conceptual')
            skill2 = Skill.objects.create(goal=goal, code=f'SK-{code}-C02', name=f'مهارة 2 {code}',
                                          skill_type='conceptual')
            chunk = Chunk.objects.create(skill=skill, code=f'CH-{code}-01', chunk_type='rule', content='قاعدة')
            Prerequisite.objects.create(skill=skill2, prerequisite=skill)
            return {'unit': unit, 'lesson': lesson, 'goal': goal, 'skill': skill, 'skill2': skill2, 'chunk': chunk}

        self.mine = content(self.sarah, 'U01')
        self.theirs = content(self.salem, 'U02')

    @staticmethod
    def ids(response):
        data = response.data['results'] if isinstance(response.data, dict) else response.data
        return sorted(row['id'] for row in data)

    def test_lists_show_only_own_content(self):
        self.client.force_authenticate(self.sarah)
        m = self.mine
        for name, obj in (('unit-list', m['unit']), ('lesson-list', m['lesson']), ('goal-list', m['goal']),
                          ('chunk-list', m['chunk'])):
            self.assertEqual(self.ids(self.client.get(reverse(name))), [obj.id], name)
        self.assertEqual(self.ids(self.client.get(reverse('skill-list'))), sorted([m['skill'].id, m['skill2'].id]))
        self.assertEqual(len(self.ids(self.client.get(reverse('prerequisite-list')))), 1)
        # L'administrateur voit tout.
        self.client.force_authenticate(self.admin)
        self.assertEqual(len(self.ids(self.client.get(reverse('unit-list')))), 2)

    def test_other_teacher_content_is_unreachable(self):
        self.client.force_authenticate(self.sarah)
        t = self.theirs
        # Lecture / modification / suppression : 404, rien ne change.
        self.assertEqual(self.client.get(reverse('unit-detail', kwargs={'pk': t['unit'].id})).status_code, 404)
        self.assertEqual(self.client.patch(reverse('lesson-detail', kwargs={'pk': t['lesson'].id}),
                                           {'title': 'x'}, format='json').status_code, 404)
        self.assertEqual(self.client.delete(reverse('skill-detail', kwargs={'pk': t['skill'].id})).status_code, 404)
        self.assertEqual(self.client.get(reverse('chunk-detail', kwargs={'pk': t['chunk'].id})).status_code, 404)
        self.assertEqual(self.client.post(reverse('lesson-publish', kwargs={'pk': t['lesson'].id})).status_code, 404)
        self.assertTrue(skill_exists(t['skill'].id))
        # Créer sous le contenu d'un autre : 403.
        r = self.client.post(reverse('lesson-list'), {'unit': t['unit'].id, 'code': 'U02-L09', 'title': 'x'},
                             format='json')
        self.assertEqual(r.status_code, 403)
        r = self.client.post(reverse('chunk-list'), {'skill': t['skill'].id, 'code': 'CH-X', 'chunk_type': 'rule',
                                                     'content': 'x'}, format='json')
        self.assertEqual(r.status_code, 403)
        # Prérequis vers une skill d'un autre enseignant : 403.
        r = self.client.post(reverse('prerequisite-list'), {'skill': self.mine['skill2'].id,
                                                            'prerequisite': t['skill'].id}, format='json')
        self.assertEqual(r.status_code, 403)
        # Candidats prérequis : seulement ses skills.
        r = self.client.get(reverse('skill-prerequisite-candidates', kwargs={'pk': self.mine['skill2'].id}))
        self.assertEqual({c['id'] for c in r.data}, {self.mine['skill'].id})
        # Activités d'unité : seulement la sienne.
        self.assertEqual(self.client.get(reverse('unit-activities', kwargs={'unit_id': t['unit'].id})).status_code, 404)
        self.assertEqual(self.client.get(reverse('unit-activities', kwargs={'unit_id': self.mine['unit'].id})).status_code, 200)

    def test_next_code_is_unique_across_teachers(self):
        self.client.force_authenticate(self.sarah)
        r = self.client.get(reverse('unit-next-code'))
        self.assertEqual(r.data['code'], 'U03')  # U02 (salem) compte aussi, sans être visible
        r = self.client.post(reverse('unit-list'), {'subject': self.subject.id, 'code': r.data['code'], 'title': 'جديدة'},
                             format='json')
        self.assertEqual(r.status_code, 201, r.data)
        self.assertEqual(Unit.objects.get(code='U03').created_by, self.sarah)


def skill_exists(pk):
    from skills.models import Skill
    return Skill.objects.filter(pk=pk).exists()
