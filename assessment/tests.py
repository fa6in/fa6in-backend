"""
assessment/tests.py

Scénario du design FATIN côté étudiant (S1 → S8) et côté enseignant
(T7, T9) :

- Parcours : les leçons s'ouvrent selon leur semaine du programme (deux
  leçons de la même semaine, même dans deux unités, sont ouvertes en même
  temps) ; un prérequis non maîtrisé est signalé mais ne verrouille pas.
- Séance (guide "Evaluation & Decision-Making Engine – MVP") : règle →
  exemple → groupe d'exercices ; une erreur ne bloque pas ; évaluation en
  fin de groupe, matrice de décision, interventions par type d'erreur,
  vérification du streak, retour au prérequis après épuisement des
  exercices, cas à revoir par l'enseignant, Learning Trace.
- Publication : liste de contrôle d'une leçon, publication d'unité,
  candidats prérequis avec détection de cycle.
"""

from decimal import Decimal

from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

from curriculum.models import Stage, Level, Subject, Unit, Lesson, Goal
from skills.models import Skill, Prerequisite, Chunk
from users.models import User, StudentProfile
from .evaluation import dominant_error_type, evaluate_results
from .models import EngineSettings, PrerequisiteReturn, StudentProgress, TeacherAlert


def make_user(username, role):
    return User.objects.create_user(
        username=username, email=f"{username}@fatin.test", password="pass1234", role=role,
    )


def make_skill(goal, code, name, order=0):
    skill = Skill.objects.create(
        goal=goal, code=code, name=name, skill_type=goal.goal_type,
        order_index=order, mastery_threshold=0.8, required_consecutive_correct=3,
    )
    Chunk.objects.create(skill=skill, code=f'{code}-R', chunk_type='rule', content='قاعدة', order_index=1)
    Chunk.objects.create(skill=skill, code=f'{code}-E', chunk_type='example', content='1/5 + 2/5 = 3/5', order_index=2)
    Chunk.objects.create(skill=skill, code=f'{code}-P1', chunk_type='practice', content='3/7 + 2/7',
                         correct_answer='5/7', difficulty=1, order_index=3, time_limit=60)
    Chunk.objects.create(skill=skill, code=f'{code}-P2', chunk_type='practice', content='4/9 + 3/9',
                         correct_answer='7/9', difficulty=2, order_index=4, time_limit=60)
    return skill


class FatinFlowTestCase(APITestCase):

    def setUp(self):
        self.teacher = make_user('zeinab', User.Role.TEACHER)
        self.student = make_user('ahmed', User.Role.STUDENT)

        stage = Stage.objects.create(name='المتوسطة', code='MID', order_index=1)
        self.level = Level.objects.create(stage=stage, name='الأولى متوسط', code='MID-1', order_index=1)
        StudentProfile.objects.create(user=self.student, level=self.level)
        self.subject = Subject.objects.create(level=self.level, name='الرياضيات')

        # Contenu ajouté par l'enseignante zeinab (elle ne gère que son contenu).
        self.u1 = Unit.objects.create(subject=self.subject, code='U01', title='الكسور', order_index=1,
                                      is_published=True, created_by=self.teacher)
        self.u2 = Unit.objects.create(subject=self.subject, code='U02', title='العمليات', order_index=2,
                                      is_published=True, created_by=self.teacher)
        self.l1 = Lesson.objects.create(unit=self.u1, code='U01-L01', title='مفهوم الكسر', order_index=1)
        self.l2 = Lesson.objects.create(unit=self.u1, code='U01-L02', title='جمع الكسور', order_index=2)
        self.l3 = Lesson.objects.create(unit=self.u2, code='U02-L01', title='الضرب', order_index=1)

        def goals(lesson):
            return (
                Goal.objects.create(lesson=lesson, goal_type='conceptual', title='مفاهيمي', order_index=1),
                Goal.objects.create(lesson=lesson, goal_type='operational', title='عملياتي', order_index=2),
            )
        g1c, g1o = goals(self.l1)
        g2c, g2o = goals(self.l2)
        g3c, _g3o = goals(self.l3)

        self.s_concept = make_skill(g1c, 'SK-U01-L01-C01', 'مفهوم الكسر')
        self.s_repr = make_skill(g1o, 'SK-U01-L01-O01', 'تمثيل الكسور')
        self.s_add_same = make_skill(g2c, 'SK-U01-L02-C01', 'جمع المتشابهة')
        self.s_add_diff = make_skill(g2o, 'SK-U01-L02-O01', 'جمع المختلفة')
        self.s_mult = make_skill(g3c, 'SK-U02-L01-C01', 'الضرب')
        Prerequisite.objects.create(skill=self.s_add_diff, prerequisite=self.s_add_same)

        for lesson in (self.l1, self.l2, self.l3):
            lesson.is_published = True
            lesson.save()

        # L'enseignant ne suit que les élèves de ses classes.
        from users.models import Classroom
        self.classroom = Classroom.objects.create(name='1M-A', level=self.level, school='مدرسة النور')
        self.classroom.teachers.add(self.teacher)
        self.classroom.students.add(self.student)

    # ---- helpers -------------------------------------------------------

    def url(self, name, **kwargs):
        return reverse(name, kwargs={'student_id': self.student.id, **kwargs})

    def master(self, skill):
        StudentProgress.objects.update_or_create(
            student=self.student, skill=skill,
            defaults={'attempts': 3, 'correct_count': 3, 'mastery': 1, 'consecutive_correct': 3,
                      'status': StudentProgress.Status.MASTERED},
        )

    def answer(self, chunk, value, time_taken=30):
        return self.client.post(self.url('student-submit-answer'),
                                {'chunk_id': chunk.id, 'answer': value, 'time_taken': time_taken})

    # ---- S2 / S3 : parcours et verrouillage --------------------------

    def test_weeks_open_successively_on_completion(self):
        # L01 (U01) et L03 (U02) sont en semaine 1, L02 (U01) en semaine 2.
        Lesson.objects.filter(pk__in=[self.l1.pk, self.l3.pk]).update(week=1)
        Lesson.objects.filter(pk=self.l2.pk).update(programme_weeks=[2, 3])
        self.client.force_authenticate(self.student)
        data = self.client.get(self.url('student-path')).data

        self.assertEqual(data['current_week'], 1)
        u1, u2 = data['units']
        # Semaine 1 : les deux leçons de la semaine 1 (unités différentes)
        # sont ouvertes, la leçon de la semaine 2 est fermée.
        self.assertEqual([l['status'] for l in u1['lessons']], ['current', 'locked'])
        self.assertEqual(u1['lessons'][1]['week'], 2)
        self.assertEqual(u1['next_opening_week'], 2)
        self.assertEqual(u2['status'], 'available')
        self.assertEqual(u2['lessons'][0]['status'], 'current')

        resp = self.client.get(self.url('student-next-action'), {'skill': self.s_add_same.id})
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(resp.data['opens_week'], 2)

        # Terminer seulement L01 ne suffit pas : L03 (semaine 1) reste à faire.
        self.master(self.s_concept)
        self.master(self.s_repr)
        data = self.client.get(self.url('student-path')).data
        self.assertEqual(data['current_week'], 1)
        self.assertEqual(data['units'][0]['lessons'][1]['status'], 'locked')

        # Toute la semaine 1 terminée : la semaine 2 s'ouvre.
        self.master(self.s_mult)
        data = self.client.get(self.url('student-path')).data
        self.assertEqual(data['current_week'], 2)
        self.assertEqual([l['status'] for l in data['units'][0]['lessons']], ['done', 'current'])
        resp = self.client.get(self.url('student-next-action'), {'skill': self.s_add_same.id})
        self.assertNotEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

    def test_prerequisite_is_reported_but_does_not_lock(self):
        self.client.force_authenticate(self.student)
        data = self.client.get(self.url('student-skill-map'), {'unit': self.u1.id}).data

        l2_skills = {s['code']: s for s in data['lessons'][1]['skills']}
        skill = l2_skills['SK-U01-L02-O01']
        self.assertEqual(skill['status'], 'available')
        self.assertEqual(skill['locked_by'], [])
        self.assertEqual(skill['missing_prerequisites'][0]['code'], 'SK-U01-L02-C01')

    def test_student_cannot_read_another_student_path(self):
        other = make_user('mariem', User.Role.STUDENT)
        self.client.force_authenticate(other)
        self.assertEqual(self.client.get(self.url('student-path')).status_code, status.HTTP_403_FORBIDDEN)

    # ---- S4 → S7 : séance ---------------------------------------------

    def test_wrong_answer_returns_feedback_sheet(self):
        self.client.force_authenticate(self.student)
        p1 = self.s_add_same.chunks.get(code__endswith='-P1')
        data = self.answer(p1, '5/14').data

        self.assertFalse(data['is_correct'])
        self.assertEqual(data['error_type'], 'concept')
        self.assertTrue(data['feedback']['message'])
        self.assertEqual(data['feedback']['example'], '1/5 + 2/5 = 3/5')
        self.assertIsNone(data['redirect'])

    # ---- Evaluation & Decision Engine (guide MVP) ---------------------

    def exercises(self, skill, categories, guided=()):
        """
        Remplace les exercices de `skill` par des QCM dont le mauvais choix
        est mappé (Error Mapping) sur la catégorie donnée.
        """
        skill.chunks.filter(chunk_type='practice').delete()
        made = []
        for i, category in enumerate(categories):
            made.append(Chunk.objects.create(
                skill=skill, code=f'{skill.code}-X{i}', chunk_type='practice', content=f'سؤال {i}',
                correct_answer='صح', difficulty=1, order_index=10 + i, is_guided=i in guided,
                options=[
                    {'id': 'a', 'text': 'صح', 'is_correct': True},
                    {'id': 'b', 'text': 'خطأ', 'is_correct': False,
                     'error_category': category, 'feedback': f'تغذية راجعة {category}'},
                ],
            ))
        return made

    def nxt(self, skill):
        return self.client.get(self.url('student-next-action'), {'skill': skill.id}).data

    def play(self, skill, outcomes):
        """Répond aux exercices servis par next-action (True = juste)."""
        served, results = [], []
        for ok in outcomes:
            step = self.nxt(skill)
            self.assertIsNotNone(step['chunk'], step)
            served.append(step['chunk']['id'])
            results.append(self.answer(Chunk.objects.get(pk=step['chunk']['id']), 'صح' if ok else 'خطأ').data)
        return served, results

    def start(self, skill):
        self.client.force_authenticate(self.student)
        self.assertEqual(self.nxt(skill)['chunk']['chunk_type'], 'rule')
        self.assertEqual(self.nxt(skill)['chunk']['chunk_type'], 'example')

    def test_evaluation_engine_rules_from_the_guide(self):
        settings = EngineSettings.load()
        r = evaluate_results([True] * 6 + [False] * 4, [], settings)
        self.assertEqual((r.mastery, r.mastery_level), (Decimal('0.60'), 'medium'))
        self.assertEqual(evaluate_results([True] * 4 + [False] * 6, [], settings).mastery_level, 'low')
        self.assertFalse(evaluate_results([True, True, True], [], settings).judged)

        # 4.2 / 4.3 : type dominant et égalités (Careless > Procedure > Concept).
        for concept, procedure, careless, expected in (
            (2, 4, 1, 'procedure'), (3, 3, 1, 'procedure'), (2, 4, 4, 'careless'),
            (3, 3, 3, 'careless'), (4, 2, 4, 'careless'), (4, 1, 1, 'concept'),
        ):
            freq = {'concept': concept, 'procedure': procedure, 'careless': careless}
            self.assertEqual(dominant_error_type(freq), expected, freq)

        # 6.4 : C W C C C -> 80 % et streak 3.
        r = evaluate_results([True, False, True, True, True], ['concept'], settings)
        self.assertEqual((r.mastery, r.mastery_level, r.correct_streak), (Decimal('0.80'), 'high', 3))

    def test_wrong_answer_does_not_block_then_procedure_intervention_and_new_group(self):
        skill = self.s_concept
        made = self.exercises(skill, ['procedural'] * 11, guided={10})
        self.start(skill)

        # Groupe de 5 : une erreur ne bloque pas, aucune décision en cours de groupe.
        served, results = self.play(skill, [False, True, False, True, True])
        self.assertEqual(len(set(served)), 5)
        self.assertNotIn(made[10].id, served)  # l'exercice guidé est réservé à l'intervention
        first = results[0]
        self.assertFalse(first['is_correct'])
        self.assertEqual(first['error_type'], 'procedure')
        self.assertEqual(first['error_source'], 'option')
        self.assertEqual(first['feedback']['message'], 'تغذية راجعة procedural')
        self.assertTrue(first['feedback']['continue'])
        self.assertIsNone(first['evaluation'])

        # Fin de groupe : 3/5 = 60 % Medium, Procedure -> intervention.
        evaluation = results[-1]['evaluation']
        self.assertEqual(evaluation['mastery'], 0.6)
        self.assertEqual(evaluation['mastery_level'], 'medium')
        self.assertEqual(evaluation['dominant_error_type'], 'procedure')
        self.assertEqual(evaluation['decision'], 'intervention')
        self.assertEqual(len(evaluation['mistakes']), 2)  # retour sur les erreurs du groupe

        # 6.2 : étapes -> exemple résolu -> exercice guidé -> exercice indépendant.
        steps = [self.nxt(skill), self.nxt(skill), self.nxt(skill)]
        self.assertEqual([s['mode'] for s in steps], ['intervention'] * 3)
        self.assertEqual([s['intervention']['step'] for s in steps],
                         ['steps_explanation', 'worked_example', 'guided_exercise'])
        self.assertEqual(steps[2]['chunk']['id'], made[10].id)
        self.assertTrue(steps[2]['instruction'])
        self.assertEqual(self.answer(made[10], 'صح').data['answer_context'], 'intervention')
        independent = self.nxt(skill)
        self.assertEqual(independent['intervention']['step'], 'independent_exercise')
        # Pas de réévaluation au milieu de l'intervention (section 7).
        self.assertIsNone(self.answer(Chunk.objects.get(pk=independent['chunk']['id']), 'خطأ').data['evaluation'])

        # Nouveau groupe, sans jamais reproposer un exercice du cycle (section 10).
        step = self.nxt(skill)
        self.assertEqual(step['mode'], 'group')
        used = set(served) | {made[10].id, independent['chunk']['id']}
        served2, results2 = self.play(skill, [True] * step['group']['total'])
        self.assertFalse(used & set(served2))

        # Learning Trace : mastery avant / après l'intervention.
        trace = self.client.get(self.url('student-learning-trace'), {'skill': skill.id}).data
        first_eval = trace['evaluations'][-1]
        self.assertEqual(first_eval['mastery_before'], '0.60')
        self.assertEqual(first_eval['intervention_status'], 'completed')
        self.assertEqual(first_eval['mastery_after'], '1.00')
        self.assertEqual(first_eval['mastery_improvement'], 0.4)

    def test_high_mastery_requires_correct_streak_before_mastered(self):
        skill = self.s_concept
        self.exercises(skill, ['concept'] * 8)
        self.start(skill)

        _served, results = self.play(skill, [True, True, True, False, True])
        evaluation = results[-1]['evaluation']
        self.assertEqual((evaluation['mastery_level'], evaluation['correct_streak']), ('high', 1))
        self.assertEqual(evaluation['decision'], 'verify_streak')
        self.assertFalse(results[-1]['mastered_now'])

        self.assertEqual(self.nxt(skill)['mode'], 'verify')
        _served, results = self.play(skill, [True, True])
        self.assertEqual(results[0]['decision'], 'verify_streak')
        self.assertTrue(results[1]['mastered_now'])
        self.assertEqual(results[1]['progress']['status'], 'mastered')
        self.assertEqual(results[1]['next_skill']['code'], 'SK-U01-L01-O01')

    def test_concept_intervention_sequence(self):
        skill = self.s_concept
        Chunk.objects.create(skill=skill, code='SK-R2', chunk_type='rule', content='شرح آخر', order_index=5)
        self.exercises(skill, ['concept'] * 10)
        self.start(skill)
        results = self.play(skill, [False, False, False, True, True])[1]
        self.assertEqual(results[-1]['evaluation']['intervention']['error_type'], 'concept')

        re_explain = self.nxt(skill)
        self.assertEqual(re_explain['intervention']['step'], 're_explain')
        self.assertEqual(re_explain['chunk']['content'], 'شرح آخر')  # explication différente
        self.assertEqual(self.nxt(skill)['intervention']['step'], 'example')
        simple = self.nxt(skill)
        self.assertEqual(simple['intervention']['step'], 'simple_exercise')
        self.answer(Chunk.objects.get(pk=simple['chunk']['id']), 'صح')
        self.assertEqual(self.nxt(skill)['intervention']['step'], 'applied_exercise')

    def test_all_wrong_exercises_return_to_prerequisite(self):
        skill = self.s_add_diff
        self.exercises(skill, ['concept'] * 4)
        self.start(skill)
        results = self.play(skill, [False] * 4)[1]
        self.assertEqual(results[-1]['decision'], 'prerequisite_return')
        self.assertEqual(results[-1]['redirect']['skill']['code'], 'SK-U01-L02-C01')

        nxt = self.nxt(skill)
        self.assertEqual(nxt['action'], 'redirect_to_prerequisite')
        self.assertEqual(nxt['chunk']['chunk_type'], 'rule')
        self.assertEqual(nxt['session']['skill']['code'], 'SK-U01-L02-C01')

        # Prérequis maîtrisé : retour sur la skill avec un nouveau cycle.
        self.master(self.s_add_same)
        nxt = self.nxt(skill)
        self.assertEqual((nxt['action'], nxt['mode']), ('show_chunk', 'group'))
        ret = PrerequisiteReturn.objects.get(from_skill=skill)
        self.assertEqual(ret.status, PrerequisiteReturn.Status.COMPLETED)

    def test_all_wrong_returns_to_prerequisite_whatever_the_error_type(self):
        skill = self.s_add_diff  # a un prérequis non maîtrisé
        self.exercises(skill, ['careless', 'concept', 'careless', 'concept', 'careless'] + ['concept'] * 5)
        self.start(skill)
        # Exercices restants, erreur careless dominante : retour quand même au prérequis.
        results = self.play(skill, [False] * 5)[1]
        evaluation = results[-1]['evaluation']
        self.assertEqual(evaluation['dominant_error_type'], 'careless')
        self.assertEqual(evaluation['decision'], 'prerequisite_return')
        self.assertEqual(results[-1]['redirect']['skill']['code'], 'SK-U01-L02-C01')
        self.assertTrue(results[-1]['redirect']['can_skip'])
        self.assertEqual(self.nxt(skill)['action'], 'redirect_to_prerequisite')

    def test_not_mastered_with_exercises_left_returns_to_exercises_not_prerequisite(self):
        skill = self.s_add_diff  # a un prérequis non maîtrisé
        self.exercises(skill, ['concept'] * 12)
        self.start(skill)
        # Une bonne réponse, il reste des exercices : retour aux exercices.
        results = self.play(skill, [True, False, False, False, False])[1]
        self.assertEqual(results[-1]['evaluation']['decision'], 'intervention')
        self.assertIsNone(results[-1]['redirect'])
        self.assertFalse(PrerequisiteReturn.objects.filter(from_skill=skill).exists())
        step = self.nxt(skill)
        self.assertEqual((step['action'], step['mode']), ('show_chunk', 'intervention'))

    def test_all_exercises_done_without_mastery_returns_to_prerequisite(self):
        skill = self.s_add_diff  # a un prérequis non maîtrisé
        self.exercises(skill, ['concept'] * 4)
        self.start(skill)
        # Une bonne réponse (pas « tout faux »), tous les exercices faits sans
        # maîtrise : retour automatique au prérequis.
        results = self.play(skill, [True, False, False, False])[1]
        last = results[-1]
        self.assertEqual(last['evaluation']['decision'], 'prerequisite_return')
        self.assertEqual(last['redirect']['skill']['code'], 'SK-U01-L02-C01')
        self.assertIn('أنهيت جميع تمارين هذه المهارة', last['redirect']['reason'])
        self.assertTrue(last['redirect']['can_skip'])
        self.assertFalse(TeacherAlert.objects.filter(code=TeacherAlert.Code.NO_PREREQ).exists())

        nxt = self.nxt(skill)
        self.assertEqual(nxt['action'], 'redirect_to_prerequisite')
        self.assertEqual(nxt['session']['skill']['code'], 'SK-U01-L02-C01')

        # Prérequis maîtrisé : retour sur la skill avec un nouveau cycle d'exercices.
        self.master(self.s_add_same)
        nxt = self.nxt(skill)
        self.assertEqual((nxt['action'], nxt['mode']), ('show_chunk', 'group'))
        self.assertEqual(PrerequisiteReturn.objects.get(from_skill=skill).status,
                         PrerequisiteReturn.Status.COMPLETED)

    def test_exhaustion_after_intervention_redirects_to_prerequisite(self):
        skill = self.s_add_diff
        self.exercises(skill, ['concept'] * 6)
        self.start(skill)
        # Groupe 1/5 juste : intervention, qui consomme le dernier exercice.
        self.play(skill, [True, False, False, False, False])
        step, guard = self.nxt(skill), 0
        while step['action'] == 'show_chunk' and step['mode'] == 'intervention' and guard < 10:
            guard += 1
            if step['chunk']['chunk_type'] == 'practice':
                self.answer(Chunk.objects.get(pk=step['chunk']['id']), 'faux')
            step = self.nxt(skill)
        # Plus aucun exercice : next-action renvoie directement vers le prérequis.
        self.assertEqual(step['action'], 'redirect_to_prerequisite')
        self.assertEqual(step['new_skill']['code'], 'SK-U01-L02-C01')

    def test_student_can_skip_prerequisite_and_move_to_another_skill(self):
        skill = self.s_add_diff
        self.exercises(skill, ['concept'] * 4)
        self.start(skill)
        self.play(skill, [False] * 4)
        nxt = self.nxt(skill)
        self.assertEqual(nxt['action'], 'redirect_to_prerequisite')
        self.assertTrue(nxt['can_skip'])
        self.assertIsNotNone(nxt['alternative_skill'])
        self.assertNotIn(nxt['alternative_skill']['id'], (skill.id, self.s_add_same.id))

        resp = self.client.post(self.url('student-skip-prerequisite'), {'skill': skill.id})
        self.assertEqual(resp.status_code, 200, resp.data)
        self.assertEqual(resp.data['skipped_prerequisite']['code'], 'SK-U01-L02-C01')
        self.assertEqual(resp.data['next_skill']['id'], nxt['alternative_skill']['id'])
        self.assertEqual(PrerequisiteReturn.objects.get(from_skill=skill).status, 'skipped')

        # Une autre skill est accessible sans faire le prérequis...
        other = Skill.objects.get(pk=resp.data['next_skill']['id'])
        self.assertEqual(self.nxt(other)['action'], 'show_chunk')
        # ... et la skill d'origine n'est plus bloquée : nouveau cycle d'exercices.
        step = self.nxt(skill)
        self.assertEqual((step['action'], step['mode']), ('show_chunk', 'group'))

        # Rien à sauter : 400.
        resp = self.client.post(self.url('student-skip-prerequisite'), {'skill': skill.id})
        self.assertEqual(resp.status_code, 400)

    def test_no_suitable_prerequisite_is_logged_for_teacher_review(self):
        skill = self.s_concept  # aucun prérequis
        self.exercises(skill, ['concept'] * 4)
        self.start(skill)
        self.play(skill, [False] * 4)

        self.client.force_authenticate(self.teacher)
        cases = self.client.get(reverse('review-case-list')).data
        rows = cases['results'] if isinstance(cases, dict) else cases
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['from_skill_code'], skill.code)
        self.assertIsNone(rows[0]['to_skill'])

        # Un nouvel épuisement ne crée pas de doublon tant que le cas est ouvert.
        self.client.force_authenticate(self.student)
        for _ in range(10):  # termine l'intervention (réponses fausses)
            step = self.nxt(skill)
            if step['mode'] != 'intervention':
                break
            if step['chunk']['chunk_type'] == 'practice':
                self.answer(Chunk.objects.get(pk=step['chunk']['id']), 'خطأ')
        self.play(skill, [False] * 4)
        self.assertEqual(PrerequisiteReturn.objects.filter(from_skill=skill).count(), 1)
        self.client.force_authenticate(self.teacher)

        resp = self.client.patch(reverse('review-case-detail', kwargs={'pk': rows[0]['id']}),
                                 {'review_note': 'تمت المتابعة'}, format='json')
        self.assertEqual(resp.data['status'], 'reviewed')
        self.assertEqual(resp.data['reviewed_by'], self.teacher.id)

    def test_engine_settings_are_configurable_by_admin_only(self):
        self.client.force_authenticate(self.teacher)
        self.assertEqual(self.client.get(reverse('engine-settings')).data['min_attempts'], 4)
        self.assertEqual(self.client.patch(reverse('engine-settings'), {'group_size': 6}).status_code,
                         status.HTTP_403_FORBIDDEN)

        self.client.force_authenticate(make_user('admin1', User.Role.ADMIN))
        self.assertEqual(self.client.patch(reverse('engine-settings'), {'group_size': 6}).data['group_size'], 6)
        resp = self.client.patch(reverse('engine-settings'), {'low_threshold': '0.90'})
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

    # ---- S1 / S8 -------------------------------------------------------

    def test_home_and_progress_summary(self):
        self.client.force_authenticate(self.student)
        p1 = self.s_concept.chunks.get(code__endswith='-P1')
        self.answer(p1, '5/7')
        self.answer(p1, 'x')

        home = self.client.get(self.url('student-home')).data
        self.assertEqual(home['resume']['skill']['code'], 'SK-U01-L01-C01')
        self.assertEqual(home['stats']['attempts_today'], 2)
        self.assertEqual(home['stats']['streak_days'], 1)
        self.assertEqual(home['subjects'][0]['skills_total'], 5)

        summary = self.client.get(self.url('student-progress-summary')).data
        self.assertEqual(summary['skills_total'], 5)
        self.assertEqual(summary['skills_in_progress'], 1)
        self.assertEqual(summary['skills_not_started'], 4)
        self.assertEqual(len(summary['weekly_activity']), 7)
        self.assertEqual(summary['weekly_activity'][-1]['attempts'], 2)
        self.assertEqual(sum(summary['errors_by_category'].values()), 1)

    # ---- T7 / T9 : éditeur de contenu ---------------------------------

    def test_prerequisite_candidates_flag_cycles(self):
        self.client.force_authenticate(self.teacher)
        url = reverse('skill-prerequisite-candidates', kwargs={'pk': self.s_add_same.id})
        states = {c['code']: c['state'] for c in self.client.get(url).data}
        self.assertEqual(states['SK-U01-L02-O01'], 'cycle')
        self.assertEqual(states['SK-U01-L01-C01'], 'available')

        url = reverse('skill-prerequisite-candidates', kwargs={'pk': self.s_add_diff.id})
        states = {c['code']: c['state'] for c in self.client.get(url).data}
        self.assertEqual(states['SK-U01-L02-C01'], 'linked')

    def test_lesson_publication_checklist_and_publish(self):
        self.client.force_authenticate(self.teacher)
        lesson = Lesson.objects.create(unit=self.u2, code='U02-L02', title='القسمة', order_index=2)
        goal = Goal.objects.create(lesson=lesson, goal_type='conceptual', title='مفاهيمي')
        Skill.objects.create(goal=goal, code='SK-U02-L02-C01', name='القسمة', skill_type='conceptual')

        check = self.client.get(reverse('lesson-publication-check', kwargs={'pk': lesson.id})).data
        self.assertFalse(check['ready'])
        by_key = {c['key']: c for c in check['checks']}
        self.assertFalse(by_key['goals']['ok'])
        self.assertTrue(by_key['no_cycles']['ok'])
        self.assertFalse(by_key['chunks']['ok'])

        resp = self.client.post(reverse('lesson-publish', kwargs={'pk': lesson.id}))
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

        check = self.client.get(reverse('lesson-publication-check', kwargs={'pk': self.l1.id})).data
        self.assertTrue(check['ready'], check)

    def test_unit_publish_requires_published_lesson(self):
        self.client.force_authenticate(self.teacher)
        unit = Unit.objects.create(subject=self.subject, code='U03', title='الهندسة', order_index=3,
                                   created_by=self.teacher)
        resp = self.client.post(reverse('unit-publish', kwargs={'pk': unit.id}))
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

        Lesson.objects.create(unit=unit, code='U03-L01', title='الأشكال', is_published=True)
        resp = self.client.post(reverse('unit-publish', kwargs={'pk': unit.id}))
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertTrue(resp.data['is_published'])

    # ---- Teacher / Admin dashboards -----------------------------------

    def test_teacher_sees_students_needing_follow_up_and_summary(self):
        self.client.force_authenticate(self.student)
        p1 = self.s_add_diff.chunks.get(code__endswith='-P1')
        for _ in range(3):
            self.answer(p1, 'x')

        self.client.force_authenticate(self.teacher)
        rows = self.client.get(reverse('teacher-dashboard-students-progress')).data
        row = next(r for r in rows if r['student_id'] == self.student.id)
        self.assertTrue(row['needs_attention'])
        self.assertIn(row['attention_reason'], ('concept_errors', 'redirects'))

        summary = self.client.get(reverse('student-summary', kwargs={'student_id': self.student.id})).data
        self.assertEqual(summary['attempts'], 3)
        self.assertEqual(sum(summary['errors_by_category'].values()), 3)

    def test_teacher_follows_only_students_of_own_classroom_and_confirms_mastery(self):
        other_teacher = make_user('salem', User.Role.TEACHER)
        other_student = make_user('fatima', User.Role.STUDENT)
        classroom = self.classroom
        self.master(self.s_concept)

        # Liste des classes et des élèves de la classe.
        self.client.force_authenticate(self.teacher)
        rows = self.client.get(reverse('classroom-list')).data
        rows = rows['results'] if isinstance(rows, dict) else rows
        self.assertEqual([r['id'] for r in rows], [classroom.id])
        data = self.client.get(reverse('classroom-students', kwargs={'pk': classroom.id})).data
        self.assertEqual([r['student_id'] for r in data['students']], [self.student.id])
        rows = self.client.get(reverse('teacher-dashboard-students-progress'), {'classroom': classroom.id}).data
        self.assertEqual([r['student_id'] for r in rows], [self.student.id])

        # L'enseignant ajoute un élève ; il peut aussi créer sa classe (il en est le seul enseignant).
        resp = self.client.post(reverse('classroom-add-students', kwargs={'pk': classroom.id}),
                                {'students': [other_student.id]}, format='json')
        self.assertEqual(resp.data['students_count'], 2)
        resp = self.client.post(reverse('classroom-list'), {'name': 'X', 'level': self.level.id}, format='json')
        self.assertEqual(resp.status_code, 201, resp.data)
        self.assertEqual(resp.data['teachers'], [self.teacher.id])
        type(classroom).objects.filter(pk=resp.data['id']).delete()

        # Fiche skills de l'élève.
        detail_url = reverse('student-skills-detail', kwargs={'student_id': self.student.id})
        data = self.client.get(detail_url).data
        self.assertEqual(data['student']['classrooms'][0]['name'], '1M-A')
        self.assertEqual(data['summary']['skills_total'], 5)
        self.assertEqual(data['summary']['mastered'], 1)
        skills = [sk for u in data['subjects'][0]['units'] for l in u['lessons'] for sk in l['skills']]
        concept = next(sk for sk in skills if sk['id'] == self.s_concept.id)
        self.assertEqual((concept['status'], concept['mastery_level']), ('mastered', 'high'))
        self.assertTrue(concept['teacher_confirmation']['can_confirm'])

        # Confirmation : seulement une skill déjà maîtrisée, une seule fois.
        def confirm(skill):
            return self.client.post(
                reverse('student-skill-confirm-mastery', kwargs={'student_id': self.student.id, 'skill_id': skill.id}),
                {'note': 'تحقق شفهي'}, format='json')
        self.assertEqual(confirm(self.s_repr).data['code'], 'not_mastered')
        resp = confirm(self.s_concept)
        self.assertEqual(resp.status_code, 200, resp.data)
        self.assertEqual(resp.data['teacher_confirmation']['confirmed_by']['id'], self.teacher.id)
        self.assertEqual(confirm(self.s_concept).data['code'], 'already_confirmed')
        concept = next(
            sk for u in self.client.get(detail_url, {'status': 'mastered'}).data['subjects'][0]['units']
            for l in u['lessons'] for sk in l['skills'] if sk['id'] == self.s_concept.id
        )
        self.assertTrue(concept['teacher_confirmation']['confirmed'])
        self.assertEqual(concept['teacher_confirmation']['note'], 'تحقق شفهي')
        self.assertEqual(StudentProgress.objects.get(student=self.student, skill=self.s_concept).status, 'mastered')

        # Un autre enseignant n'a accès ni à la classe ni à l'élève.
        self.client.force_authenticate(other_teacher)
        rows = self.client.get(reverse('classroom-list')).data
        rows = rows['results'] if isinstance(rows, dict) else rows
        self.assertEqual(rows, [])
        self.assertEqual(self.client.get(detail_url).status_code, 403)
        self.assertEqual(confirm(self.s_concept).status_code, 403)
        self.assertEqual(self.client.get(reverse('classroom-students', kwargs={'pk': classroom.id})).status_code, 404)

    # ---- Spécification « دور المعلم » : attestation, réponses, alertes ----

    def cert_url(self, skill, kind='certification'):
        return reverse(f'student-skill-{kind}', kwargs={'student_id': self.student.id, 'skill_id': skill.id})

    def test_certification_reject_with_reason_history_and_certify_all(self):
        from .models import SkillCertification
        self.master(self.s_concept)
        self.master(self.s_repr)
        StudentProgress.objects.create(student=self.student, skill=self.s_add_same, attempts=2)
        self.client.force_authenticate(self.teacher)

        # Refus : raison obligatoire (>= 10 caractères).
        r = self.client.post(self.cert_url(self.s_concept), {'value': 'rejected'}, format='json')
        self.assertEqual((r.status_code, r.data['code']), (400, 'reason_required'))
        r = self.client.post(self.cert_url(self.s_concept), {'value': 'rejected', 'reason': 'قصير'}, format='json')
        self.assertEqual(r.data['code'], 'reason_required')
        r = self.client.post(self.cert_url(self.s_concept),
                             {'value': 'rejected', 'reason': 'يجيب بسرعة دون أن يعدّ'}, format='json')
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(r.data['certification']['value'], 'rejected')
        # Refuser une skill non travaillée : impossible.
        r = self.client.post(self.cert_url(self.s_mult), {'value': 'rejected', 'reason': 'سبب طويل بما يكفي'}, format='json')
        self.assertEqual(r.data['code'], 'not_started')
        # Confirmer une skill non maîtrisée : impossible ; la refuser : possible.
        r = self.client.post(self.cert_url(self.s_add_same), {'value': 'confirmed'}, format='json')
        self.assertEqual(r.data['code'], 'not_mastered')

        # Changement d'avis : nouvelle ligne, l'ancienne est gardée.
        r = self.client.post(self.cert_url(self.s_concept), {'value': 'confirmed', 'reason': 'تحسن'}, format='json')
        self.assertEqual(r.data['certification']['value'], 'confirmed')
        history = self.client.get(self.cert_url(self.s_concept)).data['history']
        self.assertEqual([h['value'] for h in history], ['confirmed', 'rejected'])
        self.assertEqual(history[1]['reason'], 'يجيب بسرعة دون أن يعدّ')
        # La skill reste maîtrisée : l'attestation ne change pas le statut.
        self.assertEqual(StudentProgress.objects.get(student=self.student, skill=self.s_concept).status, 'mastered')

        # « تأكيد الكل » : seulement les skills maîtrisées sans attestation (s_repr).
        r = self.client.post(reverse('classroom-certify-all', kwargs={'pk': self.classroom.id}), {}, format='json')
        self.assertEqual(r.data['confirmed'], 1)
        r = self.client.post(reverse('classroom-certify-all', kwargs={'pk': self.classroom.id}), {}, format='json')
        self.assertEqual(r.data['confirmed'], 0)
        self.assertEqual(SkillCertification.objects.filter(student=self.student).count(), 3)

        detail = self.client.get(reverse('student-skills-detail', kwargs={'student_id': self.student.id})).data
        self.assertEqual((detail['summary']['confirmed'], detail['summary']['to_confirm']), (2, 0))

    def test_skill_answers_list_choice_and_error_type(self):
        skill = self.s_concept
        self.exercises(skill, ['procedural'] * 6)
        self.start(skill)
        self.play(skill, [False, True])
        self.client.force_authenticate(self.teacher)
        rows = self.client.get(self.cert_url(skill, 'answers')).data['answers']
        self.assertEqual(len(rows), 2)
        self.assertEqual((rows[0]['selected_option'], rows[0]['is_correct'], rows[0]['error_type']), ('خطأ', False, 'procedure'))
        self.assertEqual(rows[0]['feedback'], 'تغذية راجعة procedural')
        self.assertEqual((rows[0]['context'], rows[0]['correct_answer']), ('group', 'صح'))
        self.assertTrue(rows[1]['is_correct'])

    def test_alert_no_prereq_on_exhaustion_without_duplicates_and_close(self):
        from .models import TeacherAlert
        skill = self.s_concept  # aucun prérequis
        self.exercises(skill, ['concept'] * 4)
        self.start(skill)
        self.play(skill, [True, False, False, False])  # épuisé, non maîtrisé
        alerts = TeacherAlert.objects.filter(teacher=self.teacher, student=self.student, code='NO_PREREQ')
        self.assertEqual(alerts.count(), 1)

        self.client.force_authenticate(self.teacher)
        rows = self.client.get(reverse('alert-list'), {'status': 'open'}).data
        rows = rows['results'] if isinstance(rows, dict) else rows
        self.assertEqual([(a['code'], a['skill']) for a in rows], [('NO_PREREQ', skill.id)])
        cls = self.client.get(reverse('classroom-list')).data
        cls = cls['results'] if isinstance(cls, dict) else cls
        self.assertEqual(cls[0]['open_alerts'], 1)
        r = self.client.patch(reverse('alert-detail', kwargs={'pk': rows[0]['id']}),
                              {'status': 'closed', 'note': 'تحدثت مع وليّه'}, format='json')
        self.assertEqual((r.data['status'], r.data['note']), ('closed', 'تحدثت مع وليّه'))
        self.assertIsNotNone(r.data['closed_at'])

        other = make_user('salem', User.Role.TEACHER)
        self.client.force_authenticate(other)
        rows = self.client.get(reverse('alert-list')).data
        self.assertEqual(rows['results'] if isinstance(rows, dict) else rows, [])

    def test_prerequisite_chain_stops_at_max_depth_with_alert(self):
        from .models import TeacherAlert
        # Chaîne : add_diff -> add_same -> repr -> concept (profondeur max 2).
        Prerequisite.objects.create(skill=self.s_add_same, prerequisite=self.s_repr)
        Prerequisite.objects.create(skill=self.s_repr, prerequisite=self.s_concept)
        for skill in (self.s_add_diff, self.s_add_same, self.s_repr):
            self.exercises(skill, ['concept'] * 6)
        self.client.force_authenticate(self.student)
        steps = []
        for skill in (self.s_add_diff, self.s_add_same, self.s_repr):
            self.nxt(skill), self.nxt(skill)  # règle, exemple
            steps.append(self.play(skill, [False] * 5)[1][-1])
        self.assertEqual([r['decision'] for r in steps], ['prerequisite_return', 'prerequisite_return', 'intervention'])
        self.assertIsNone(steps[2]['redirect'])
        alert = TeacherAlert.objects.get(teacher=self.teacher, code='PREREQ_CHAIN')
        self.assertEqual([c['code'] for c in alert.data['chain']],
                         [self.s_add_diff.code, self.s_add_same.code, self.s_repr.code, self.s_concept.code])

    def test_classroom_dashboard_overview_and_access_restricted_everywhere(self):
        skill = self.s_concept
        self.exercises(skill, ['concept'] * 6)
        self.start(skill)
        self.play(skill, [False, False])
        self.client.force_authenticate(self.teacher)
        data = self.client.get(reverse('classroom-dashboard', kwargs={'pk': self.classroom.id})).data
        overview = data['overview']
        self.assertEqual(overview['class_size'], 1)
        self.assertEqual(overview['struggling_skills'][0]['skill']['id'], skill.id)
        self.assertEqual(overview['struggling_skills'][0]['dominant_error_type'], 'concept')
        self.assertEqual(overview['error_distribution']['concept'], 2)
        self.assertEqual(data['students'][0]['open_alerts'], 0)

        # Un enseignant sans classe ne voit plus rien des anciennes API.
        other = make_user('salem', User.Role.TEACHER)
        self.client.force_authenticate(other)
        self.assertEqual(self.client.get(reverse('teacher-dashboard-students-progress')).data, [])
        self.assertEqual(self.client.get(reverse('student-summary', kwargs={'student_id': self.student.id})).status_code, 403)
        self.assertEqual(self.client.get(reverse('student-error-analysis', kwargs={'student_id': self.student.id})).status_code, 403)
        self.assertEqual(self.client.get(self.url('student-learning-trace')).status_code, 403)
        self.assertEqual(self.client.get(reverse('teacher-dashboard-overview')).data['total_students'], 0)

    # ---- Rattrapage d'un élève arrivé en retard (« اختبار الاستدراك ») ----

    def test_catchup_proposal_by_class_week_and_sending(self):
        from .models import CatchUpItem
        for lesson, week in ((self.l1, 1), (self.l2, 2), (self.l3, 3)):
            lesson.week = week
            lesson.save()
        self.master(self.s_concept)
        self.client.force_authenticate(self.teacher)

        # La classe en est à la semaine 3 : semaines 1 et 2 à rattraper.
        r = self.client.patch(reverse('classroom-week', kwargs={'pk': self.classroom.id}), {'current_week': 3}, format='json')
        self.assertEqual((r.status_code, r.data['current_week']), (200, 3))
        data = self.client.get(self.url('student-catch-up-proposal')).data
        proposed = [sk['id'] for u in data['units'] for sk in u['skills']]
        self.assertEqual(data['week'], 3)
        self.assertEqual(data['threshold'], 0.7)
        self.assertEqual(proposed, [self.s_repr.id, self.s_add_same.id, self.s_add_diff.id])  # s_concept maîtrisée, s_mult semaine 3

        r = self.client.post(self.url('student-catch-up'), {'skills': proposed}, format='json')
        self.assertEqual(r.status_code, 201, r.data)
        self.assertEqual((r.data['status'], r.data['progress'], r.data['class_week']), ('sent', {'done': 0, 'total': 3}, 3))
        r = self.client.post(self.url('student-catch-up'), {'skills': proposed}, format='json')
        self.assertEqual(r.data['code'], 'nothing_to_catch_up')
        self.assertEqual(CatchUpItem.objects.filter(student=self.student, status='open').count(), 3)

        # L'élève voit sa liste de rattrapage sur son accueil.
        self.client.force_authenticate(self.student)
        home = self.client.get(self.url('student-home')).data
        self.assertEqual([i['skill']['id'] for i in home['catch_up']], proposed)
        self.assertEqual(self.client.post(self.url('student-catch-up'), {'skills': proposed}, format='json').status_code, 403)

        # Un autre enseignant : 403.
        self.client.force_authenticate(make_user('salem', User.Role.TEACHER))
        self.assertEqual(self.client.get(self.url('student-catch-up-proposal')).status_code, 403)

    def test_catchup_skill_mastered_at_70_percent_then_alert(self):
        from .models import CatchUpPlan, TeacherAlert
        settings = EngineSettings.load()
        settings.group_size = settings.min_attempts = 4
        settings.save()
        self.exercises(self.s_concept, ['concept'] * 8)
        self.exercises(self.s_repr, ['concept'] * 8)
        self.client.force_authenticate(self.teacher)
        plan_id = self.client.post(self.url('student-catch-up'), {'skills': [self.s_concept.id]}, format='json').data['id']

        # 3/4 = 75 % et 3 justes de suite : maîtrisée en rattrapage (seuil 70 %)...
        self.start(self.s_concept)
        self.assertEqual(self.nxt(self.s_concept)['session']['skill']['mastery_threshold'], 0.7)
        last = self.play(self.s_concept, [False, True, True, True])[1][-1]
        self.assertTrue(last['mastered_now'], last.get('decision'))
        # ... mais pas une skill normale (seuil 80 %).
        self.start(self.s_repr)
        last = self.play(self.s_repr, [False, True, True, True])[1][-1]
        self.assertFalse(last['mastered_now'])

        plan = CatchUpPlan.objects.get(pk=plan_id)
        self.assertEqual(plan.status, 'done')
        self.assertIsNotNone(plan.finished_at)
        self.assertTrue(TeacherAlert.objects.filter(teacher=self.teacher, student=self.student, code='PLACEMENT_DONE').exists())

    def test_catchup_cancel(self):
        self.client.force_authenticate(self.teacher)
        plan = self.client.post(self.url('student-catch-up'), {'skills': [self.s_concept.id, self.s_repr.id]}, format='json').data
        r = self.client.delete(self.url('student-catch-up-plan', plan_id=plan['id']))
        self.assertEqual(r.data['status'], 'cancelled')
        self.assertEqual(self.client.get(self.url('student-catch-up')).data['items'], [])

    def test_admin_attention_and_wilaya_reports(self):
        admin = make_user('boss', User.Role.ADMIN)
        self.client.force_authenticate(admin)
        unit = Unit.objects.create(subject=self.subject, code='U03', title='الهندسة', order_index=3)
        lesson = Lesson.objects.create(unit=unit, code='U03-L01', title='الأشكال')
        Goal.objects.create(lesson=lesson, goal_type='conceptual', title='مفاهيمي')

        items = self.client.get(reverse('reports-attention')).data
        kinds = {(i['kind'], i['code']) for i in items}
        self.assertIn(('unit_unpublished', 'U03'), kinds)
        missing = next(i for i in items if i['kind'] == 'lesson_missing_goal')
        self.assertEqual((missing['code'], missing['missing']), ('U03-L01', 'operational'))
        self.assertEqual(self.client.get(reverse('reports-by-wilaya')).status_code, status.HTTP_200_OK)
        usage = self.client.get(reverse('reports-usage'), {'days': 7}).data
        self.assertEqual(len(usage['daily']), 7)


class AccountFlowTestCase(APITestCase):

    def test_public_registration_cannot_create_admin_and_stores_level(self):
        stage = Stage.objects.create(name='المتوسطة', code='MID', order_index=1)
        level = Level.objects.create(stage=stage, name='الأولى متوسط', code='MID-1', order_index=1)
        payload = {
            'username': 'ahmed', 'email': 'a@fatin.test', 'password': 'Str0ng!pass',
            'password_confirm': 'Str0ng!pass', 'role': 'admin',
        }
        resp = self.client.post(reverse('register'), payload)
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

        resp = self.client.post(reverse('register'), {**payload, 'role': 'student', 'level': level.id})
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED, resp.data)
        self.assertEqual(User.objects.get(username='ahmed').student_profile.level, level)

    def test_register_with_admin_token_creates_admin_roles(self):
        payload = {'username': 'sidiR', 'email': 'sidiR@fatin.test', 'password': 'Passw0rd!2026',
                   'password_confirm': 'Passw0rd!2026', 'first_name': 'Fatima', 'role': 'regional_admin'}
        # Sans jeton, ou avec celui d'un enseignant : refusé.
        self.assertEqual(self.client.post(reverse('register'), payload).status_code, status.HTTP_400_BAD_REQUEST)
        self.client.force_authenticate(make_user('zeinab', User.Role.TEACHER))
        self.assertEqual(self.client.post(reverse('register'), payload).status_code, status.HTTP_400_BAD_REQUEST)

        # Avec le jeton d'un admin : créé, sans jeton émis pour le nouveau compte.
        self.client.force_authenticate(make_user('boss', User.Role.ADMIN))
        resp = self.client.post(reverse('register'), payload)
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED, resp.data)
        self.assertEqual(resp.data['user']['role'], 'regional_admin')
        self.assertNotIn('access', resp.data)

        # Un admin régional ne crée pas d'admin système.
        self.client.force_authenticate(User.objects.get(username='sidiR'))
        resp = self.client.post(reverse('register'), {**payload, 'username': 'x', 'email': 'x@fatin.test', 'role': 'admin'})
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

    def test_createsuperuser_gets_admin_role(self):
        root = User.objects.create_superuser(username='root', email='root@fatin.test', password='x')
        self.assertEqual(root.role, User.Role.ADMIN)

    def test_admin_creates_user_with_temporary_password(self):
        admin = make_user('boss', User.Role.ADMIN)
        teacher = make_user('zeinab', User.Role.TEACHER)
        payload = {'username': 'khadija', 'email': 'kh@fatin.test', 'password': 'Tmp!pass123',
                   'role': 'regional_admin', 'first_name': 'خديجة'}

        self.client.force_authenticate(teacher)
        self.assertEqual(self.client.post(reverse('user-list'), payload).status_code, status.HTTP_403_FORBIDDEN)

        self.client.force_authenticate(admin)
        resp = self.client.post(reverse('user-list'), payload)
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED, resp.data)
        self.assertNotIn('password', resp.data)
        self.assertTrue(User.objects.get(username='khadija').check_password('Tmp!pass123'))

    def test_verify_reset_code_counts_attempts(self):
        from users.models import PasswordResetCode
        user = make_user('ahmed', User.Role.STUDENT)
        code = PasswordResetCode.create_for_user(user)
        wrong = '0000' if code.code != '0000' else '1111'

        resp = self.client.post(reverse('verify-reset-code'), {'email': user.email, 'code': wrong})
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(resp.data['remaining_attempts'], 4)

        resp = self.client.post(reverse('verify-reset-code'), {'email': user.email, 'code': code.code})
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertTrue(resp.data['valid'])

    def test_student_cannot_escalate_role_but_admin_can_disable(self):
        student = make_user('ahmed', User.Role.STUDENT)
        admin = make_user('boss', User.Role.ADMIN)

        self.client.force_authenticate(student)
        self.client.patch(reverse('profile'), {'role': 'admin'})
        self.client.patch(reverse('user-detail', kwargs={'pk': student.id}), {'role': 'admin'})
        student.refresh_from_db()
        self.assertEqual(student.role, User.Role.STUDENT)
        self.assertEqual(self.client.delete(reverse('user-detail', kwargs={'pk': student.id})).status_code,
                         status.HTTP_403_FORBIDDEN)

        self.client.force_authenticate(admin)
        resp = self.client.patch(reverse('user-detail', kwargs={'pk': student.id}), {'is_active': False, 'role': 'teacher'})
        self.assertEqual(resp.status_code, status.HTTP_200_OK, resp.data)
        student.refresh_from_db()
        self.assertFalse(student.is_active)
        self.assertEqual(student.role, User.Role.TEACHER)


class TeacherUnitForClassroomTestCase(APITestCase):
    """
    L'enseignant importe une unité (leçons, objectifs, skills, exercices,
    relation de prérequis) en choisissant la matière ET sa classe, avec les
    mêmes API que l'écran d'import du frontend. Vérifie que :
    - seuls les élèves de cette classe voient l'unité, leçon par leçon selon
      leur semaine (semaine 1 ouverte, semaine 2 fermée jusqu'à la fin de la 1) ;
    - les élèves d'une autre classe du même niveau ne la voient pas (parcours,
      accueil, carte des skills, séance, rattrapage) et gardent leurs cours :
      les unités sans classe (pour tout le niveau) et celles de leur classe ;
    - la relation de prérequis importée fonctionne pour la classe concernée ;
    - l'enseignant ne peut choisir que ses classes, du niveau de la matière.
    """

    def setUp(self):
        from users.models import Classroom

        stage = Stage.objects.create(name='الابتدائي', code='PRIM', order_index=1)
        self.level = Level.objects.create(stage=stage, name='الخامسة', code='P5', order_index=5)
        other_level = Level.objects.create(stage=stage, name='الرابعة', code='P4', order_index=4)
        self.subject = Subject.objects.create(level=self.level, name='الرياضيات')

        self.teacher = make_user('sarah', User.Role.TEACHER)
        self.other_teacher = make_user('salem', User.Role.TEACHER)
        self.class_a = Classroom.objects.create(name='5A', level=self.level)
        self.class_b = Classroom.objects.create(name='5B', level=self.level)
        self.class_4 = Classroom.objects.create(name='4A', level=other_level)
        self.class_a.teachers.add(self.teacher)
        self.class_4.teachers.add(self.teacher)
        self.class_b.teachers.add(self.other_teacher)

        self.ali = make_user('ali', User.Role.STUDENT)      # 5A : classe visée
        self.mona = make_user('mona', User.Role.STUDENT)    # 5B : même niveau, autre classe
        for student, classroom in ((self.ali, self.class_a), (self.mona, self.class_b)):
            StudentProfile.objects.create(user=student, level=self.level)
            classroom.students.add(student)

        # Unité existante sans classe : pour tout le niveau.
        self.common = Unit.objects.create(subject=self.subject, code='U00', title='مراجعة', order_index=0,
                                          is_published=True)
        lesson = Lesson.objects.create(unit=self.common, code='U00-L01', title='مراجعة عامة', order_index=1)
        gc = Goal.objects.create(lesson=lesson, goal_type='conceptual', title='م', order_index=1)
        go = Goal.objects.create(lesson=lesson, goal_type='operational', title='ع', order_index=2)
        self.common_skill = make_skill(gc, 'SK-U00-C', 'مراجعة 1')
        make_skill(go, 'SK-U00-O', 'مراجعة 2')
        lesson.is_published = True
        lesson.save()

    # ---- import de l'unité par l'enseignant (mêmes appels que le frontend) ----

    def post(self, name, body, expected=201, **kwargs):
        r = self.client.post(reverse(name, kwargs=kwargs or None), body, format='json')
        self.assertEqual(r.status_code, expected, r.data)
        return r.data

    def import_unit(self, classrooms):
        self.client.force_authenticate(self.teacher)
        unit = self.post('unit-list', {'subject': self.subject.id, 'code': 'U05', 'title': 'الكسور',
                                       'order_index': 5, 'classrooms': classrooms})
        skills = {}
        for number, week in ((1, 1), (2, 2)):
            lesson = self.post('lesson-list', {'unit': unit['id'], 'code': f'U05-L0{number}',
                                               'title': f'الدرس {number}', 'order_index': number, 'week': week})
            for goal_type, order in (('conceptual', 1), ('operational', 2)):
                goal = self.post('goal-list', {'lesson': lesson['id'], 'goal_type': goal_type,
                                               'title': goal_type, 'order_index': order})
                code = f'SK-U05-L0{number}-{goal_type[0].upper()}'
                skill = self.post('skill-list', {'goal': goal['id'], 'code': code, 'name': code,
                                                 'skill_type': goal_type, 'order_index': 1})
                skills[(number, goal_type)] = skill['id']
                chunks = [('rule', 'قاعدة', None), ('example', 'مثال', None)] + [
                    ('practice', f'سؤال {i}', 'صح') for i in range(5)
                ]
                for i, (chunk_type, content, answer) in enumerate(chunks):
                    body = {'skill': skill['id'], 'code': f'{code}-{i}', 'chunk_type': chunk_type,
                            'content': content, 'order_index': i, 'difficulty': 1}
                    if answer:
                        body.update({'correct_answer': answer, 'options': [
                            {'id': 'a', 'text': 'صح', 'is_correct': True},
                            {'id': 'b', 'text': 'خطأ', 'is_correct': False, 'error_category': 'concept'},
                        ]})
                    self.post('chunk-list', body)
        # Relation dans l'unité : la skill opérationnelle de L01 a pour prérequis la conceptuelle.
        self.post('prerequisite-list', {'skill': skills[(1, 'operational')],
                                        'prerequisite': skills[(1, 'conceptual')]})
        for number in (1, 2):
            lesson_id = Lesson.objects.get(code=f'U05-L0{number}').id
            self.post('lesson-publish', {}, expected=200, pk=lesson_id)
        self.post('unit-publish', {}, expected=200, pk=unit['id'])
        self.client.force_authenticate(None)
        return unit, {key: Skill.objects.get(pk=pk) for key, pk in skills.items()}

    # ---- côté élève ----------------------------------------------------

    def path(self, student):
        self.client.force_authenticate(student)
        r = self.client.get(reverse('student-path', kwargs={'student_id': student.id}),
                            {'subject': self.subject.id})
        self.assertEqual(r.status_code, 200, r.data)
        return r.data

    def next_action(self, student, skill):
        self.client.force_authenticate(student)
        return self.client.get(reverse('student-next-action', kwargs={'student_id': student.id}),
                               {'skill': skill.id})

    def master(self, student, skill):
        StudentProgress.objects.update_or_create(
            student=student, skill=skill,
            defaults={'attempts': 5, 'correct_count': 5, 'mastery': 1, 'consecutive_correct': 5,
                      'status': StudentProgress.Status.MASTERED},
        )

    def test_only_the_selected_class_sees_the_unit_by_week(self):
        unit, skills = self.import_unit([self.class_a.id])
        self.assertEqual(Unit.objects.get(pk=unit['id']).classrooms.get(), self.class_a)

        # Élève de 5A : l'unité commune + l'unité importée ; semaine 1 ouverte, semaine 2 fermée.
        data = self.path(self.ali)
        self.assertEqual([u['code'] for u in data['units']], ['U00', 'U05'])
        u05 = data['units'][1]
        self.assertEqual(data['current_week'], 1)
        self.assertEqual([(l['week'], l['status']) for l in u05['lessons']], [(1, 'current'), (2, 'locked')])
        self.assertEqual(u05['next_opening_week'], 2)
        self.assertEqual(self.next_action(self.ali, skills[(1, 'conceptual')]).status_code, 200)
        locked = self.next_action(self.ali, skills[(2, 'conceptual')])
        self.assertEqual((locked.status_code, locked.data['code'], locked.data['opens_week']),
                         (403, 'lesson_locked', 2))

        # Semaine 1 terminée : la semaine 2 s'ouvre pour lui.
        self.master(self.ali, skills[(1, 'conceptual')])
        self.master(self.ali, skills[(1, 'operational')])
        data = self.path(self.ali)
        self.assertEqual(data['current_week'], 2)
        self.assertEqual([l['status'] for l in data['units'][1]['lessons']], ['done', 'current'])
        self.assertEqual(self.next_action(self.ali, skills[(2, 'conceptual')]).status_code, 200)

        # Élève de 5B (même niveau) : ne voit que l'unité commune ; la semaine
        # ouverte ne tient pas compte de l'unité de 5A.
        data = self.path(self.mona)
        self.assertEqual([u['code'] for u in data['units']], ['U00'])
        self.assertIsNone(data['current_week'])
        hidden = self.next_action(self.mona, skills[(1, 'conceptual')])
        self.assertEqual((hidden.status_code, hidden.data['code']), (404, 'not_in_your_class'))
        self.assertEqual(self.next_action(self.mona, self.common_skill).status_code, 200)

        # Ni dans la carte des skills de l'unité, ni dans l'accueil.
        self.client.force_authenticate(self.mona)
        skill_map_url = reverse('student-skill-map', kwargs={'student_id': self.mona.id})
        self.assertEqual(self.client.get(skill_map_url, {'unit': unit['id']}).status_code, 404)
        common_map = self.client.get(skill_map_url, {'unit': self.common.id})
        self.assertEqual(common_map.status_code, 200)
        self.assertIn('SK-U00-C', str(common_map.data))
        home = self.client.get(reverse('student-home', kwargs={'student_id': self.mona.id})).data
        self.assertNotIn('الكسور', str(home))
        self.assertNotIn('SK-U05', str(home))

    def test_imported_prerequisite_relation_works_for_the_class(self):
        _unit, skills = self.import_unit([self.class_a.id])
        skill = skills[(1, 'operational')]
        self.client.force_authenticate(self.ali)
        url = reverse('student-submit-answer', kwargs={'student_id': self.ali.id})
        self.assertEqual(self.next_action(self.ali, skill).data['chunk']['chunk_type'], 'rule')
        self.assertEqual(self.next_action(self.ali, skill).data['chunk']['chunk_type'], 'example')
        for _ in range(5):  # tout le groupe faux
            step = self.next_action(self.ali, skill).data
            self.client.post(url, {'chunk_id': step['chunk']['id'], 'answer': 'خطأ', 'time_taken': 20})
        redirect = self.next_action(self.ali, skill).data
        self.assertEqual(redirect['action'], 'redirect_to_prerequisite')
        self.assertEqual(redirect['new_skill']['id'], skills[(1, 'conceptual')].id)

    def test_teacher_can_only_target_own_class_of_the_subject_level(self):
        self.client.force_authenticate(self.teacher)
        body = {'subject': self.subject.id, 'code': 'U09', 'title': 'x'}
        r = self.client.post(reverse('unit-list'), {**body, 'classrooms': [self.class_b.id]}, format='json')
        self.assertEqual(r.status_code, 400)
        self.assertIn("n'enseignez pas", str(r.data['classrooms']))
        r = self.client.post(reverse('unit-list'), {**body, 'classrooms': [self.class_4.id]}, format='json')
        self.assertEqual(r.status_code, 400)
        self.assertIn('autre niveau', str(r.data['classrooms']))
        self.assertFalse(Unit.objects.filter(code='U09').exists())

    def test_catch_up_proposal_ignores_other_class_units(self):
        _unit, skills = self.import_unit([self.class_a.id])
        Lesson.objects.filter(unit=self.common).update(week=1)
        self.client.force_authenticate(self.other_teacher)
        r = self.client.get(reverse('student-catch-up-proposal', kwargs={'student_id': self.mona.id}), {'week': 5})
        self.assertEqual(r.status_code, 200, r.data)
        self.assertNotIn('SK-U05', str(r.data))
        self.assertIn('SK-U00-C', str(r.data))
