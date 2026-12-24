"""
users/serializers.py
"""

from django.contrib.auth.password_validation import validate_password
from rest_framework import serializers

from curriculum.models import Level, Stage
from .models import Classroom, User, Wilaya, StudentProfile, TeacherProfile


class WilayaSerializer(serializers.ModelSerializer):
    class Meta:
        model = Wilaya
        fields = ['id', 'code', 'name']


class StudentProfileSerializer(serializers.ModelSerializer):
    level_name = serializers.CharField(source='level.name', read_only=True)

    class Meta:
        model = StudentProfile
        fields = [
            'id', 'user', 'level', 'level_name', 'address',
            'enrollment_date', 'parent_name', 'parent_phone',
        ]
        read_only_fields = ['enrollment_date']


class TeacherProfileSerializer(serializers.ModelSerializer):
    levels = serializers.PrimaryKeyRelatedField(queryset=Level.objects.all(), many=True, required=False)
    levels_detail = serializers.SerializerMethodField()

    class Meta:
        model = TeacherProfile
        fields = ['id', 'user', 'qualification', 'subjects', 'years_of_experience', 'levels', 'levels_detail']

    def get_levels_detail(self, obj):
        return [{'id': level.id, 'name': level.name} for level in obj.levels.all()]


class UserSerializer(serializers.ModelSerializer):
    """
    Serializer de lecture/mise à jour standard (sans mot de passe).
    """
    student_profile = StudentProfileSerializer(read_only=True)
    teacher_profile = TeacherProfileSerializer(read_only=True)
    wilaya_name = serializers.CharField(source='wilaya.name', read_only=True)

    class Meta:
        model = User
        fields = [
            'id', 'username', 'email', 'first_name', 'last_name', 'role',
            'wilaya', 'wilaya_name', 'phone_number', 'profile_image',
            'date_of_birth', 'school', 'is_active', 'date_joined', 'last_login',
            'student_profile', 'teacher_profile',
        ]
        # role / is_active ne sont modifiables que par un administrateur
        # (AdminUserUpdateSerializer) : sinon un étudiant pourrait s'attribuer
        # le rôle 'admin' via /auth/profile/.
        read_only_fields = ['id', 'date_joined', 'last_login', 'is_active', 'role']

    def validate_wilaya(self, value):
        """La wilaya d'un élève est celle de sa classe : on change de classe, pas de wilaya."""
        student = self.instance
        if student is not None and student.role == User.Role.STUDENT:
            classroom = Classroom.objects.filter(students=student).exclude(wilaya=None).first()
            if classroom is not None and value is not None and value.pk != classroom.wilaya_id:
                raise serializers.ValidationError(
                    "La wilaya d'un élève est celle de sa classe : changez-le de classe pour changer de wilaya."
                )
        return value


class AdminUserUpdateSerializer(UserSerializer):
    """Mise à jour d'un compte par un administrateur (rôle, activation, niveaux enseignés)."""
    levels = serializers.PrimaryKeyRelatedField(
        queryset=Level.objects.all(), many=True, write_only=True, required=False,
        help_text="Niveaux enseignés (TeacherProfile.levels), pour un enseignant.",
    )

    class Meta(UserSerializer.Meta):
        fields = UserSerializer.Meta.fields + ['levels']
        read_only_fields = ['id', 'date_joined', 'last_login']

    def update(self, instance, validated_data):
        levels = validated_data.pop('levels', None)
        user = super().update(instance, validated_data)
        if levels is not None and user.role == User.Role.TEACHER:
            profile, _created = TeacherProfile.objects.get_or_create(user=user)
            profile.levels.set(levels)
        return user

    def validate_role(self, value):
        request = self.context.get('request')
        if value == User.Role.ADMIN and request and request.user.role != User.Role.ADMIN:
            raise serializers.ValidationError("Seul un administrateur système peut attribuer ce rôle.")
        return value


class UserRegistrationSerializer(serializers.ModelSerializer):
    """
    Serializer dédié à l'inscription : gère le hashage du mot de passe
    et la création du profil approprié (étudiant ou enseignant).
    """
    password = serializers.CharField(write_only=True, validators=[validate_password])
    password_confirm = serializers.CharField(write_only=True)
    level = serializers.PrimaryKeyRelatedField(
        queryset=Level.objects.all(), write_only=True, required=False, allow_null=True,
        help_text="Année scolaire de l'étudiant (StudentProfile.level).",
    )
    levels = serializers.PrimaryKeyRelatedField(
        queryset=Level.objects.all(), many=True, write_only=True, required=False,
        help_text="Niveaux enseignés (TeacherProfile.levels), un ou plusieurs.",
    )

    # L'inscription publique ne peut créer que des étudiants et enseignants ;
    # les comptes d'administration sont créés par un admin (UserViewSet).
    allowed_roles = (User.Role.STUDENT, User.Role.TEACHER)

    class Meta:
        model = User
        fields = [
            'id', 'username', 'email', 'password', 'password_confirm',
            'first_name', 'last_name', 'role', 'wilaya', 'phone_number',
            'date_of_birth', 'school', 'level', 'levels',
        ]

    def validate_role(self, value):
        if value not in self.allowed_roles:
            raise serializers.ValidationError("Ce rôle ne peut pas être attribué ici.")
        return value

    def validate(self, attrs):
        if attrs['password'] != attrs.pop('password_confirm'):
            raise serializers.ValidationError(
                {'password_confirm': 'Les mots de passe ne correspondent pas.'}
            )
        return attrs

    def create(self, validated_data):
        password = validated_data.pop('password')
        level = validated_data.pop('level', None)
        levels = validated_data.pop('levels', [])
        user = User(**validated_data)
        user.set_password(password)
        user.save()

        if user.role == User.Role.STUDENT:
            StudentProfile.objects.create(user=user, level=level)
        elif user.role == User.Role.TEACHER:
            profile, _created = TeacherProfile.objects.get_or_create(user=user)
            profile.levels.set(levels)

        return user


class AdminUserCreateSerializer(UserRegistrationSerializer):
    """
    Création d'un compte par un administrateur (écran A3 "مستخدم جديد") :
    tous les rôles, mot de passe temporaire sans confirmation. Un admin
    régional ne peut pas créer d'admin système.
    """
    password_confirm = serializers.CharField(write_only=True, required=False)

    def validate_role(self, value):
        request = self.context.get('request')
        if value == User.Role.ADMIN and request and request.user.role != User.Role.ADMIN:
            raise serializers.ValidationError("Seul un administrateur système peut créer un administrateur.")
        return value

    def validate(self, attrs):
        confirm = attrs.pop('password_confirm', None)
        if confirm is not None and confirm != attrs['password']:
            raise serializers.ValidationError(
                {'password_confirm': 'Les mots de passe ne correspondent pas.'}
            )
        return attrs


class ChangePasswordSerializer(serializers.Serializer):
    old_password = serializers.CharField(write_only=True)
    new_password = serializers.CharField(write_only=True, validators=[validate_password])


class ForgotPasswordSerializer(serializers.Serializer):
    email = serializers.EmailField()


class VerifyResetCodeSerializer(serializers.Serializer):
    email = serializers.EmailField()
    code = serializers.CharField(max_length=4, min_length=4)


class ResetPasswordSerializer(serializers.Serializer):
    email = serializers.EmailField()
    code = serializers.CharField(max_length=4, min_length=4)
    new_password = serializers.CharField(write_only=True, validators=[validate_password])
    new_password_confirm = serializers.CharField(write_only=True)

    def validate(self, attrs):
        if attrs['new_password'] != attrs['new_password_confirm']:
            raise serializers.ValidationError(
                {'new_password_confirm': 'Les mots de passe ne correspondent pas.'}
            )
        return attrs


class ClassroomSerializer(serializers.ModelSerializer):
    level_name = serializers.CharField(source='level.name', read_only=True)
    stage = serializers.IntegerField(source='level.stage_id', read_only=True)
    stage_name = serializers.CharField(source='level.stage.name', read_only=True)
    wilaya_name = serializers.CharField(source='wilaya.name', read_only=True, default=None)
    teachers = serializers.PrimaryKeyRelatedField(
        many=True, required=False, queryset=User.objects.filter(role=User.Role.TEACHER),
    )
    students = serializers.PrimaryKeyRelatedField(
        many=True, required=False, queryset=User.objects.filter(role=User.Role.STUDENT),
    )
    students_count = serializers.SerializerMethodField()
    open_alerts = serializers.SerializerMethodField()
    calendar_week = serializers.SerializerMethodField()

    class Meta:
        model = Classroom
        fields = [
            'id', 'name', 'stage', 'stage_name', 'level', 'level_name', 'school', 'wilaya', 'wilaya_name',
            'teachers', 'students', 'students_count', 'open_alerts', 'current_week', 'calendar_week',
            'is_active', 'created_at',
        ]
        read_only_fields = ['created_at']

    def get_students_count(self, obj):
        return obj.students.count()

    def get_calendar_week(self, obj):
        """Semaine du calendrier scolaire, proposée quand current_week est vide (2.3)."""
        from curriculum.models import AcademicYear
        return AcademicYear.current_week()

    def validate_teachers(self, value):
        if len(value) > 1:
            raise serializers.ValidationError("Une classe n'a qu'un seul enseignant.")
        return value

    def get_open_alerts(self, obj):
        """3.1 : alertes ouvertes de l'enseignant connecté pour les élèves de la classe."""
        from assessment.models import TeacherAlert

        request = self.context.get('request')
        alerts = TeacherAlert.objects.filter(student__in=obj.students.all(), status=TeacherAlert.Status.OPEN)
        if request is not None and request.user.role == User.Role.TEACHER:
            alerts = alerts.filter(teacher=request.user)
        return alerts.count()


class TeacherClassroomSerializer(ClassroomSerializer):
    """
    Classe créée / modifiée par un enseignant.

    - L'enseignant en devient le seul enseignant (teachers en lecture seule).
    - Wilaya : celle de l'enseignant (lecture seule) ; école : par défaut la sienne.
    - Les élèves s'ajoutent ensuite (create-students / add-students).
    - Niveau : un de ses niveaux s'il en a ; modifiable seulement si la classe est vide.
    """

    # Redéclarés en lecture seule (read_only_fields ne s'applique pas aux champs déclarés).
    teachers = serializers.PrimaryKeyRelatedField(many=True, read_only=True)
    students = serializers.PrimaryKeyRelatedField(many=True, read_only=True)
    wilaya = serializers.PrimaryKeyRelatedField(read_only=True)

    class Meta(ClassroomSerializer.Meta):
        read_only_fields = ['created_at']

    def validate_level(self, level):
        teacher = self.context['request'].user
        profile = getattr(teacher, 'teacher_profile', None)
        levels = set(profile.levels.values_list('id', flat=True)) if profile else set()
        if levels and level.id not in levels:
            raise serializers.ValidationError(
                "Ce niveau ne fait pas partie des niveaux que vous enseignez "
                "(ajoutez-le d'abord à votre profil)."
            )
        if self.instance is not None and level.id != self.instance.level_id and self.instance.students.exists():
            raise serializers.ValidationError(
                "Impossible de changer le niveau d'une classe qui a des élèves : "
                "créez une autre classe ou transférez d'abord les élèves."
            )
        return level

    def validate(self, attrs):
        teacher = self.context['request'].user
        name = (attrs.get('name') or getattr(self.instance, 'name', '')).strip()
        level = attrs.get('level') or getattr(self.instance, 'level', None)
        if not name:
            raise serializers.ValidationError({'name': ["Le nom de la classe est obligatoire."]})
        if 'name' in attrs:
            attrs['name'] = name
        same = Classroom.objects.filter(teachers=teacher, name__iexact=name, level=level)
        if self.instance is not None:
            same = same.exclude(pk=self.instance.pk)
        if same.exists():
            raise serializers.ValidationError({'name': ["Vous avez déjà une classe avec ce nom pour ce niveau."]})
        return attrs


class ClassroomStudentsSerializer(serializers.Serializer):
    """Corps de add_students / remove_students : {"students": [ids]}."""
    students = serializers.PrimaryKeyRelatedField(
        many=True, queryset=User.objects.filter(role=User.Role.STUDENT),
    )



class TeacherStudentCreateSerializer(serializers.Serializer):
    """Un élève créé par son enseignant (email facultatif)."""
    first_name = serializers.CharField(max_length=150)
    last_name = serializers.CharField(max_length=150, required=False, allow_blank=True, default='')
    username = serializers.CharField(max_length=150)
    password = serializers.CharField(write_only=True, validators=[validate_password])
    email = serializers.EmailField(required=False, allow_blank=True, default='')
    phone_number = serializers.CharField(max_length=20, required=False, allow_blank=True, default='')

    def validate_username(self, value):
        value = value.strip()
        if User.objects.filter(username__iexact=value).exists():
            raise serializers.ValidationError("Ce nom d'utilisateur existe déjà.")
        return value

    def validate_email(self, value):
        value = (value or '').strip()
        if value and User.objects.filter(email__iexact=value).exists():
            raise serializers.ValidationError("Cet email est déjà utilisé.")
        return value


class TeacherStudentsCreateSerializer(serializers.Serializer):
    """
    Corps de create-students : {"stage": id, "level": id, "students": [{...}, ...]}.

    L'étape et le niveau sont obligatoires : les leçons dépendent du niveau,
    et un même nom de niveau peut exister dans plusieurs étapes. Le niveau
    doit appartenir à l'étape et être celui de la classe (context['classroom']).
    """
    stage = serializers.PrimaryKeyRelatedField(queryset=Stage.objects.all())
    level = serializers.PrimaryKeyRelatedField(queryset=Level.objects.select_related('stage'))
    students = TeacherStudentCreateSerializer(many=True, allow_empty=False)

    def validate(self, attrs):
        stage, level = attrs['stage'], attrs['level']
        if level.stage_id != stage.id:
            raise serializers.ValidationError({'level': ["Ce niveau n'appartient pas à cette étape."]})
        classroom = self.context.get('classroom')
        if classroom is not None and level.id != classroom.level_id:
            raise serializers.ValidationError({'level': ["Ce niveau n'est pas celui de la classe."]})
        return attrs

    def validate_students(self, rows):
        names = [r['username'].lower() for r in rows]
        emails = [r['email'].lower() for r in rows if r['email']]
        if len(set(names)) != len(names):
            raise serializers.ValidationError("Le même nom d'utilisateur apparaît deux fois.")
        if len(set(emails)) != len(emails):
            raise serializers.ValidationError("Le même email apparaît deux fois.")
        return rows
