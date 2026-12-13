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
