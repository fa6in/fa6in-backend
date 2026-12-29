"""
users/views.py
"""

from rest_framework import viewsets, permissions, status, generics
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.tokens import RefreshToken
from rest_framework_simplejwt.exceptions import TokenError
from django.contrib.auth import authenticate
from django.db import transaction

import logging

from .models import Classroom, User, Wilaya, StudentProfile, TeacherProfile, PasswordResetCode
from .serializers import (
    ClassroomSerializer,
    ClassroomStudentsSerializer,
    UserSerializer,
    UserRegistrationSerializer,
    AdminUserCreateSerializer,
    AdminUserUpdateSerializer,
    WilayaSerializer,
    StudentProfileSerializer,
    TeacherProfileSerializer,
    ChangePasswordSerializer,
    ForgotPasswordSerializer,
    ResetPasswordSerializer,
    VerifyResetCodeSerializer,
)
from django.conf import settings
from utilities.emailjs import send_password_reset_code_email

logger = logging.getLogger(__name__)


class IsOwnerOrAdmin(permissions.BasePermission):
    """
    Un utilisateur ne peut voir/modifier que son propre compte,
    sauf s'il est admin ou regional_admin.
    """

    def has_object_permission(self, request, view, obj):
        if request.user.role in (User.Role.ADMIN, User.Role.REGIONAL_ADMIN):
            return True
        return obj == request.user


class IsAdminOrRegionalAdmin(permissions.BasePermission):
    """
    Réservé aux administrateurs (système ou régionaux).
    """

    def has_permission(self, request, view):
        return bool(
            request.user
            and request.user.is_authenticated
            and request.user.role in (User.Role.ADMIN, User.Role.REGIONAL_ADMIN)
        )


class WilayaViewSet(viewsets.ModelViewSet):
    queryset = Wilaya.objects.all()
    serializer_class = WilayaSerializer
    permission_classes = [permissions.IsAuthenticatedOrReadOnly]
    search_fields = ['name', 'code']


class UserViewSet(viewsets.ModelViewSet):
    """
    CRUD sur les utilisateurs. La création publique passe par /auth/register/.
    """
    queryset = User.objects.select_related('wilaya').all()
    serializer_class = UserSerializer
    permission_classes = [permissions.IsAuthenticated, IsOwnerOrAdmin]
    filterset_fields = ['role', 'wilaya', 'is_active']
    search_fields = ['username', 'email', 'first_name', 'last_name']

    def get_queryset(self):
        qs = super().get_queryset()
        user = self.request.user
        if user.role in (User.Role.ADMIN, User.Role.REGIONAL_ADMIN):
            return qs
        return qs.filter(id=user.id)

    def get_serializer_class(self):
        if self.action == 'create':
            return AdminUserCreateSerializer
        if self.action in ('update', 'partial_update') \
                and self.request.user.role in (User.Role.ADMIN, User.Role.REGIONAL_ADMIN):
            return AdminUserUpdateSerializer
        return UserSerializer

    def get_permissions(self):
        if self.action in ('create', 'destroy'):
            return [permissions.IsAuthenticated(), IsAdminOrRegionalAdmin()]
        return super().get_permissions()

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = serializer.save()
        return Response(UserSerializer(user, context={'request': request}).data, status=status.HTTP_201_CREATED)

    @action(detail=False, methods=['get'], permission_classes=[permissions.IsAuthenticated])
    def me(self, request):
        serializer = self.get_serializer(request.user)
        return Response(serializer.data)

    @action(detail=True, methods=['post'], permission_classes=[permissions.IsAuthenticated])
    def change_password(self, request, pk=None):
        user = self.get_object()
        if user != request.user:
            return Response(
                {'detail': "Vous ne pouvez modifier que votre propre mot de passe."},
                status=status.HTTP_403_FORBIDDEN,
            )
        serializer = ChangePasswordSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        if not user.check_password(serializer.validated_data['old_password']):
            return Response({'old_password': 'Mot de passe incorrect.'}, status=status.HTTP_400_BAD_REQUEST)

        user.set_password(serializer.validated_data['new_password'])
        user.save()
        return Response({'detail': 'Mot de passe mis à jour avec succès.'})


class StudentProfileViewSet(viewsets.ModelViewSet):
    queryset = StudentProfile.objects.select_related('user', 'level').all()
    serializer_class = StudentProfileSerializer
    permission_classes = [permissions.IsAuthenticated]
    filterset_fields = ['level']

    def get_queryset(self):
        qs = super().get_queryset()
        user = self.request.user
        if user.role in (User.Role.ADMIN, User.Role.REGIONAL_ADMIN, User.Role.TEACHER):
            return qs
        return qs.filter(user=user)


class TeacherProfileViewSet(viewsets.ModelViewSet):
    queryset = TeacherProfile.objects.select_related('user').all()
    serializer_class = TeacherProfileSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        qs = super().get_queryset()
        user = self.request.user
        if user.role in (User.Role.ADMIN, User.Role.REGIONAL_ADMIN):
            return qs
        return qs.filter(user=user)


class AdminStudentListView(generics.ListAPIView):
    """
    GET /api/auth/admin/students/
    Liste de tous les étudiants, réservée aux administrateurs.
    """
    serializer_class = UserSerializer
    permission_classes = [permissions.IsAuthenticated, IsAdminOrRegionalAdmin]
    filterset_fields = ['wilaya', 'is_active']
    search_fields = ['username', 'email', 'first_name', 'last_name']
    queryset = User.objects.filter(role=User.Role.STUDENT).select_related(
        'wilaya', 'student_profile', 'student_profile__level'
    )


class AdminTeacherListView(generics.ListAPIView):
    """
    GET /api/auth/admin/teachers/
    Liste de tous les enseignants, réservée aux administrateurs.
    """
    serializer_class = UserSerializer
    permission_classes = [permissions.IsAuthenticated, IsAdminOrRegionalAdmin]
    filterset_fields = ['wilaya', 'is_active']
    search_fields = ['username', 'email', 'first_name', 'last_name']
    queryset = User.objects.filter(role=User.Role.TEACHER).select_related(
        'wilaya', 'teacher_profile'
    )


class AdminStudentDetailView(generics.RetrieveAPIView):
    """
    GET /api/auth/admin/students/<id>/
    Détail d'un étudiant, réservé aux administrateurs.
    """
    serializer_class = UserSerializer
    permission_classes = [permissions.IsAuthenticated, IsAdminOrRegionalAdmin]
    queryset = User.objects.filter(role=User.Role.STUDENT).select_related(
        'wilaya', 'student_profile', 'student_profile__level'
    )


class AdminTeacherDetailView(generics.RetrieveAPIView):
    """
    GET /api/auth/admin/teachers/<id>/
    Détail d'un enseignant, réservé aux administrateurs.
    """
    serializer_class = UserSerializer
    permission_classes = [permissions.IsAuthenticated, IsAdminOrRegionalAdmin]
    queryset = User.objects.filter(role=User.Role.TEACHER).select_related(
        'wilaya', 'teacher_profile'
    )


def _jwt_pair_for(user):
    refresh = RefreshToken.for_user(user)
    return {'access': str(refresh.access_token), 'refresh': str(refresh)}


class RegisterView(generics.CreateAPIView):
    """
    POST /api/auth/register/
    Inscription publique (étudiant ou enseignant) + émission access/refresh JWT.

    Appelée avec le jeton d'un admin (ou admin régional), elle se comporte
    comme POST /api/auth/users/ : tous les rôles sont permis (un admin
    régional ne crée pas d'admin système) et aucun jeton n'est émis pour le
    nouveau compte (l'admin reste connecté).
    """
    queryset = User.objects.all()
    serializer_class = UserRegistrationSerializer
    permission_classes = [permissions.AllowAny]

    def _by_admin(self):
        user = self.request.user
        return bool(user and user.is_authenticated and user.role in (User.Role.ADMIN, User.Role.REGIONAL_ADMIN))

    def get_serializer_class(self):
        return AdminUserCreateSerializer if self._by_admin() else UserRegistrationSerializer

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = serializer.save()
        if self._by_admin():
            return Response({'user': UserSerializer(user).data}, status=status.HTTP_201_CREATED)
        return Response(
            {**_jwt_pair_for(user), 'user': UserSerializer(user).data},
            status=status.HTTP_201_CREATED,
        )


class LoginView(APIView):
    """
    POST /api/auth/login/  {username, password} -> {access, refresh, user}
    """
    permission_classes = [permissions.AllowAny]

    def post(self, request):
        username = request.data.get('username')
        password = request.data.get('password')
        user = authenticate(request, username=username, password=password)
        if user is None:
            return Response({'detail': "Identifiants invalides."}, status=status.HTTP_401_UNAUTHORIZED)
        return Response({**_jwt_pair_for(user), 'user': UserSerializer(user).data})


class MeView(generics.RetrieveAPIView):
    """
    GET /api/auth/me/ -> infos de l'utilisateur authentifié.
    """
    serializer_class = UserSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_object(self):
        return self.request.user


class ProfileView(generics.RetrieveUpdateAPIView):
    """
    GET/PUT/PATCH /api/auth/profile/
    Consultation et mise à jour du profil de l'utilisateur authentifié.
    """
    serializer_class = UserSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_object(self):
        return self.request.user


class ForgotPasswordView(APIView):
    """
    POST /api/auth/forgot-password/  {email}
    Génère un code à 4 chiffres et l'envoie par email s'il existe un compte
    avec cette adresse. La réponse est volontairement générique pour ne pas
    révéler si l'email est enregistré.
    """
    permission_classes = [permissions.AllowAny]

    def post(self, request):
        serializer = ForgotPasswordSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        email = serializer.validated_data['email']

        user = User.objects.filter(email__iexact=email).first()
        if user is not None:
            reset_code = PasswordResetCode.create_for_user(user)
            try:
                send_password_reset_code_email(user, reset_code.code)
            except Exception:
                # L'envoi de l'email ne doit jamais faire échouer la requête ;
                # le code reste valide même si la notification échoue.
                logger.exception("Échec de l'envoi du code de réinitialisation à %s", user.email)

        return Response({
            'detail': "Si cet email est associé à un compte, un code de vérification a été envoyé.",
            'expires_in_minutes': getattr(settings, 'PASSWORD_RESET_CODE_VALIDITY_MINUTES', 10),
            'max_attempts': getattr(settings, 'PASSWORD_RESET_CODE_MAX_ATTEMPTS', 5),
        })


class VerifyResetCodeView(APIView):
    """
    POST /api/auth/verify-reset-code/  {email, code}
    Étape 2/3 du flux "نسيت كلمة المرور" : vérifie le code sans changer le
    mot de passe. Chaque code erroné consomme une tentative.
    """
    permission_classes = [permissions.AllowAny]

    def post(self, request):
        serializer = VerifyResetCodeSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        max_attempts = getattr(settings, 'PASSWORD_RESET_CODE_MAX_ATTEMPTS', 5)

        user = User.objects.filter(email__iexact=data['email']).first()
        reset_code = (
            user.password_reset_codes.filter(is_used=False).order_by('-created_at').first()
            if user else None
        )
        if reset_code is None or not reset_code.is_valid():
            return Response(
                {'detail': "Code invalide ou expiré.", 'remaining_attempts': 0},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if reset_code.code != data['code']:
            reset_code.attempts += 1
            reset_code.save(update_fields=['attempts'])
            return Response(
                {
                    'detail': "Code invalide ou expiré.",
                    'remaining_attempts': max(0, max_attempts - reset_code.attempts),
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        return Response({
            'valid': True,
            'expires_at': reset_code.expires_at,
            'remaining_attempts': max(0, max_attempts - reset_code.attempts),
        })


class ResetPasswordView(APIView):
    """
    POST /api/auth/reset-password/  {email, code, new_password, new_password_confirm}
    Vérifie le code reçu par email puis réinitialise le mot de passe.
    """
    permission_classes = [permissions.AllowAny]

    def post(self, request):
        serializer = ResetPasswordSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        user = User.objects.filter(email__iexact=data['email']).first()
        if user is None:
            return Response({'detail': "Code invalide ou expiré."}, status=status.HTTP_400_BAD_REQUEST)

        reset_code = user.password_reset_codes.filter(is_used=False).order_by('-created_at').first()
        if reset_code is None or not reset_code.is_valid():
            return Response({'detail': "Code invalide ou expiré."}, status=status.HTTP_400_BAD_REQUEST)

        if reset_code.code != data['code']:
            reset_code.attempts += 1
            reset_code.save(update_fields=['attempts'])
            return Response({'detail': "Code invalide ou expiré."}, status=status.HTTP_400_BAD_REQUEST)

        user.set_password(data['new_password'])
        user.save()

        reset_code.is_used = True
        reset_code.save(update_fields=['is_used'])

        return Response({'detail': "Mot de passe réinitialisé avec succès."})


class LogoutView(APIView):
    """
    POST /api/auth/logout/  {refresh} -> blackliste le refresh token.
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        refresh_token = request.data.get('refresh')
        if not refresh_token:
            return Response({'refresh': "Ce champ est requis."}, status=status.HTTP_400_BAD_REQUEST)
        try:
            RefreshToken(refresh_token).blacklist()
        except TokenError:
            return Response({'detail': "Token invalide ou déjà expiré."}, status=status.HTTP_400_BAD_REQUEST)
        return Response({'detail': "Déconnexion réussie."}, status=status.HTTP_205_RESET_CONTENT)


class IsTeacherOrAdminUser(permissions.BasePermission):
    """Enseignants et administrateurs."""

    def has_permission(self, request, view):
        return bool(
            request.user and request.user.is_authenticated
            and request.user.role in (User.Role.TEACHER, User.Role.ADMIN, User.Role.REGIONAL_ADMIN)
        )


class ClassroomViewSet(viewsets.ModelViewSet):
    """
    /api/auth/classrooms/

    - Enseignant : voit uniquement ses classes ; peut créer sa classe (il en
      devient le seul enseignant, wilaya = la sienne), la modifier, la supprimer
      si elle est vide, et ajouter / retirer des élèves (add_students / remove_students).
    - Administrateur : création, modification, suppression de toutes les classes.
    - GET /classrooms/{id}/students/ : élèves de la classe avec leur progression.
    """
    serializer_class = ClassroomSerializer
    permission_classes = [IsTeacherOrAdminUser]
    filterset_fields = ['level', 'school', 'wilaya', 'is_active']
    search_fields = ['name', 'school']

    def get_queryset(self):
        qs = Classroom.objects.select_related('level__stage', 'wilaya').prefetch_related('teachers', 'students')
        if self.request.user.role == User.Role.TEACHER:
            qs = qs.filter(teachers=self.request.user)
        return qs

    WRITE_ACTIONS = ('create', 'update', 'partial_update', 'destroy')

    def _is_teacher(self):
        return self.request.user.role == User.Role.TEACHER

    def get_serializer_class(self):
        from .serializers import TeacherClassroomSerializer

        if self._is_teacher() and self.action in ('create', 'update', 'partial_update'):
            return TeacherClassroomSerializer
        return ClassroomSerializer

    @transaction.atomic
    def perform_create(self, serializer):
        if not self._is_teacher():
            serializer.save()
            return
        teacher = self.request.user
        school = (serializer.validated_data.get('school') or '').strip() or teacher.school or ''
        classroom = serializer.save(wilaya_id=teacher.wilaya_id, school=school)
        classroom.teachers.add(teacher)
        # La classe compte parmi les niveaux qu'il enseigne.
        profile, _created = TeacherProfile.objects.get_or_create(user=teacher)
        profile.levels.add(classroom.level)

    def perform_update(self, serializer):
        classroom = serializer.save()
        if self._is_teacher():
            # Nouveau niveau de la classe : il rejoint les niveaux enseignés.
            profile, _created = TeacherProfile.objects.get_or_create(user=self.request.user)
            profile.levels.add(classroom.level)

    def perform_destroy(self, instance):
        if self._is_teacher() and instance.students.exists():
            raise ValidationError({'detail': (
                "La classe a encore des élèves : transférez-les ou retirez-les avant de la supprimer."
            )})
        instance.delete()

    def _change_students(self, request, add):
        from .classrooms import can_place

        classroom = self.get_object()  # un enseignant n'atteint que ses classes
        body = ClassroomStudentsSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        students = body.validated_data['students']
        if add:
            # Un élève n'a qu'une classe : l'ajouter ici le retire de l'autre
            # (transfert). Depuis la classe d'un autre enseignant : admin seulement.
            refused = [s.username for s in students if not can_place(request.user, s, classroom)]
            if refused:
                raise PermissionDenied(
                    "Élève dans la classe d'un autre enseignant : seul l'administrateur peut le transférer "
                    f"({', '.join(refused)})."
                )
            classroom.students.add(*students)
        else:
            classroom.students.remove(*students)
        return Response(ClassroomSerializer(classroom).data)

    @action(detail=True, methods=['post'], url_path='create-students')
    def create_students(self, request, pk=None):
        """
        POST /api/auth/classrooms/{id}/create-students/
        {"stage": id, "level": id,
         "students": [{"first_name", "last_name", "username", "password", "email"?}, ...]}

        L'enseignant crée les comptes de ses élèves : ils entrent directement
        dans cette classe et prennent sa wilaya et son école. L'étape et le
        niveau sont obligatoires et doivent être ceux de la classe.
        Sans email, un email interne est attribué. Tout ou rien.
        """
        from .classrooms import internal_email
        from .serializers import TeacherStudentsCreateSerializer

        classroom = self.get_object()
        body = TeacherStudentsCreateSerializer(data=request.data, context={'classroom': classroom})
        body.is_valid(raise_exception=True)
        level = body.validated_data['level']
        created = []
        with transaction.atomic():
            for row in body.validated_data['students']:
                student = User(
                    username=row['username'], first_name=row['first_name'].strip(),
                    last_name=row['last_name'].strip(), email=row['email'] or internal_email(row['username']),
                    phone_number=row['phone_number'], role=User.Role.STUDENT,
                    wilaya_id=classroom.wilaya_id, school=classroom.school,
                )
                student.set_password(row['password'])
                student.save()
                StudentProfile.objects.get_or_create(user=student, defaults={'level': level})
                created.append(student)
            classroom.students.add(*created)
        return Response({
            'classroom': self._brief(classroom),
            'created': [
                {'id': s.id, 'username': s.username, 'first_name': s.first_name, 'last_name': s.last_name,
                 'email': s.email, 'wilaya': s.wilaya_id,
                 'stage': level.stage_id, 'stage_name': level.stage.name,
                 'level': level.id, 'level_name': level.name}
                for s in created
            ],
        }, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=['post'], url_path='add-students')
    def add_students(self, request, pk=None):
        return self._change_students(request, add=True)

    @action(detail=True, methods=['post'], url_path='remove-students')
    def remove_students(self, request, pk=None):
        return self._change_students(request, add=False)

    @staticmethod
    def _brief(classroom):
        return {'id': classroom.id, 'name': classroom.name, 'level': classroom.level_id,
                'level_name': classroom.level.name, 'stage': classroom.level.stage_id,
                'stage_name': classroom.level.stage.name, 'school': classroom.school,
                'current_week': classroom.current_week}

    def _student_rows(self, classroom):
        from analytics.views import students_progress_rows  # évite un import circulaire
        from analytics.serializers import ClassDashboardRowSerializer
        from assessment.models import TeacherAlert

        rows = ClassDashboardRowSerializer(students_progress_rows(students=classroom.students.all()), many=True).data
        alerts = TeacherAlert.objects.filter(student__in=classroom.students.all(), status=TeacherAlert.Status.OPEN)
        if self.request.user.role == User.Role.TEACHER:
            alerts = alerts.filter(teacher=self.request.user)
        counts = {}
        for student_id in alerts.values_list('student_id', flat=True):
            counts[student_id] = counts.get(student_id, 0) + 1
        for row in rows:
            row['open_alerts'] = counts.get(row['student_id'], 0)
        return rows

    @action(detail=True, methods=['get'])
    def students(self, request, pk=None):
        """3.2 أ : élèves de la classe (skills, mastery, suivi, alertes ouvertes)."""
        classroom = self.get_object()
        return Response({'classroom': self._brief(classroom), 'students': self._student_rows(classroom)})

    @action(detail=True, methods=['get'])
    def dashboard(self, request, pk=None):
        """3.2 : liste des élèves + « صورة القسم » (skills difficiles, répartition des erreurs)."""
        from analytics.views import classroom_overview

        classroom = self.get_object()
        teacher = request.user if request.user.role == User.Role.TEACHER else None
        return Response({
            'classroom': self._brief(classroom),
            'students': self._student_rows(classroom),
            'overview': classroom_overview(classroom.students.all(), teacher=teacher),
        })

    @action(detail=True, methods=['patch'], url_path='week')
    def week(self, request, pk=None):
        """
        2.3 : l'enseignant indique la semaine où en est sa classe
        {"current_week": 5} (null = suivre le calendrier scolaire). Sert à
        proposer le test de rattrapage des élèves arrivés en retard.
        """
        classroom = self.get_object()
        value = request.data.get('current_week')
        if value in (None, ''):
            classroom.current_week = None
        else:
            try:
                value = int(value)
            except (TypeError, ValueError):
                value = 0
            if not 1 <= value <= 52:
                return Response({'current_week': "Semaine entre 1 et 52."}, status=status.HTTP_400_BAD_REQUEST)
            classroom.current_week = value
        classroom.save(update_fields=['current_week'])
        return Response(self.get_serializer(classroom).data)

    @action(detail=True, methods=['post'], url_path='certify-all')
    def certify_all(self, request, pk=None):
        """
        3.5 « تأكيد الكل » : confirme toutes les skills maîtrisées des élèves de
        la classe sans attestation. ?unit=<id> pour se limiter à une unité.
        """
        from assessment import teacher as teacher_svc
        from skills.models import Skill

        classroom = self.get_object()
        unit_id = request.query_params.get('unit') or request.data.get('unit')
        skill_ids = None
        if unit_id:
            skill_ids = list(Skill.objects.filter(goal__lesson__unit_id=unit_id).values_list('id', flat=True))
        created = teacher_svc.certify_all(
            classroom.students.all(), request.user, skill_ids, (request.data.get('note') or '').strip(),
        )
        return Response({'classroom': self._brief(classroom), 'unit': unit_id, 'confirmed': created})
