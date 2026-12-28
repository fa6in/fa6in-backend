"""
curriculum/views.py
"""

from django.db import transaction
from django.http import HttpResponse
from rest_framework import viewsets, permissions, status
from rest_framework.decorators import action
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from skills.publishing import lesson_publication_checks
from users.models import User
from .models import Stage, Level, Subject, Unit, Lesson, Goal
from .ownership import TeacherOwnContentMixin
from .serializers import (
    StageSerializer,
    LevelSerializer,
    SubjectSerializer,
    UnitListSerializer,
    UnitDetailSerializer,
    LessonListSerializer,
    LessonDetailSerializer,
    GoalSerializer,
)


class IsTeacherOrAdminOrReadOnly(permissions.BasePermission):
    """
    Lecture ouverte à tous les utilisateurs authentifiés.
    Écriture réservée aux enseignants, admins régionaux et admins.
    """

    def has_permission(self, request, view):
        if request.method in permissions.SAFE_METHODS:
            return request.user and request.user.is_authenticated
        return bool(
            request.user
            and request.user.is_authenticated
            and request.user.role in (User.Role.TEACHER, User.Role.REGIONAL_ADMIN, User.Role.ADMIN)
        )


class PublicReadMixin:
    """
    Lecture publique (formulaire d'inscription : choix de l'année scolaire),
    écriture réservée aux enseignants / admins.
    """

    def get_permissions(self):
        if self.request.method in permissions.SAFE_METHODS:
            return [permissions.AllowAny()]
        return super().get_permissions()


class StageViewSet(PublicReadMixin, viewsets.ModelViewSet):
    queryset = Stage.objects.order_by('order_index', 'code')
    serializer_class = StageSerializer
    permission_classes = [IsTeacherOrAdminOrReadOnly]
    search_fields = ['name', 'code']


class LevelViewSet(PublicReadMixin, viewsets.ModelViewSet):
    queryset = Level.objects.select_related('stage').order_by('stage__order_index', 'order_index', 'code')
    serializer_class = LevelSerializer
    permission_classes = [IsTeacherOrAdminOrReadOnly]
    filterset_fields = ['stage']
    search_fields = ['name', 'code']


class SubjectViewSet(viewsets.ModelViewSet):
    queryset = Subject.objects.select_related('level').all()
    serializer_class = SubjectSerializer
    permission_classes = [IsTeacherOrAdminOrReadOnly]
    filterset_fields = ['level', 'is_active']
    search_fields = ['name']


class UnitViewSet(TeacherOwnContentMixin, viewsets.ModelViewSet):
    owner_path = 'created_by'
    queryset = Unit.objects.select_related('subject', 'created_by').prefetch_related('classrooms').all()
    permission_classes = [IsTeacherOrAdminOrReadOnly]
    filterset_fields = ['subject', 'is_published', 'classrooms']
    search_fields = ['code', 'title', 'central_question']

    def get_serializer_class(self):
        if self.action == 'list':
            return UnitListSerializer
        return UnitDetailSerializer

    def create(self, request, *args, **kwargs):
        """
        POST /api/curriculum/units/

        Le body peut être un objet (une unité) ou une liste d'objets
        (création en lot). En lot, tout est créé dans une seule transaction :
        si une unité est invalide, aucune n'est créée et la réponse 400
        contient les erreurs dans le même ordre que la liste envoyée.
        """
        if not isinstance(request.data, list):
            return super().create(request, *args, **kwargs)

        if not request.data:
            return Response({'detail': "La liste des unités est vide."}, status=status.HTTP_400_BAD_REQUEST)

        serializer = self.get_serializer(data=request.data, many=True)
        serializer.is_valid(raise_exception=True)

        # Le validateur d'unicité ne voit que la base : on vérifie aussi les
        # doublons de `code` à l'intérieur de la liste envoyée.
        codes = [item.get('code') for item in serializer.validated_data]
        duplicates = sorted({c for c in codes if codes.count(c) > 1})
        if duplicates:
            return Response(
                {'detail': "Codes en double dans la liste.", 'duplicates': duplicates},
                status=status.HTTP_400_BAD_REQUEST,
            )

        with transaction.atomic():
            serializer.save(created_by=request.user)
        return Response(serializer.data, status=status.HTTP_201_CREATED)

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user)

    @action(detail=False, methods=['get'])
    def next_code(self, request):
        """
        GET /api/curriculum/units/next_code/?prefix=U
        Prochain code d'unité libre dans toute l'application (les codes sont
        uniques alors qu'un enseignant ne voit que ses unités). Ne révèle que
        le code, pas le contenu des autres enseignants.
        """
        import re

        prefix = (request.query_params.get('prefix') or 'U').strip()[:10] or 'U'
        pattern = re.compile(rf'^{re.escape(prefix)}(\d+)$')
        numbers = [
            int(m.group(1)) for code in Unit.objects.filter(code__startswith=prefix).values_list('code', flat=True)
            if (m := pattern.match(code))
        ]
        width = 2
        return Response({'code': f"{prefix}{str((max(numbers) if numbers else 0) + 1).zfill(width)}"})

    @action(detail=True, methods=['post'])
    def publish(self, request, pk=None):
        """
        POST /api/curriculum/units/<id>/publish/
        Une unité n'est visible par les étudiants qu'une fois publiée, et
        seulement si au moins une de ses leçons l'est.
        """
        unit = self.get_object()
        if not unit.lessons.filter(is_published=True).exists():
            return Response(
                {'detail': "Publication refusée : l'unité doit contenir au moins une leçon publiée."},
                status=400,
            )
        unit.is_published = True
        unit.save(update_fields=['is_published'])
        return Response(UnitDetailSerializer(unit, context={'request': request}).data)

    @action(detail=True, methods=['get'])
    def sections(self, request, pk=None):
        """
        GET /api/curriculum/units/<id>/sections/
        Les "sections" d'une unité correspondent à ses leçons.
        """
        unit = self.get_object()
        lessons = unit.lessons.all()
        return Response(LessonListSerializer(lessons, many=True).data)


class LessonViewSet(TeacherOwnContentMixin, viewsets.ModelViewSet):
    owner_path = 'unit__created_by'
    parent_fields = ('unit',)
    queryset = Lesson.objects.select_related('unit').prefetch_related('goals').all()
    permission_classes = [IsTeacherOrAdminOrReadOnly]
    filterset_fields = ['unit', 'is_published']
    search_fields = ['code', 'title']

    def get_serializer_class(self):
        if self.action == 'list':
            return LessonListSerializer
        return LessonDetailSerializer

    @action(detail=True, methods=['get'])
    def publication_check(self, request, pk=None):
        """
        GET /api/curriculum/lessons/<id>/publication_check/
        Liste de contrôle de l'écran T9 (voir skills/publishing.py).
        """
        return Response(lesson_publication_checks(self.get_object()))

    @action(detail=True, methods=['post'])
    def publish(self, request, pk=None):
        """
        Publie la leçon si toutes les règles de publication sont respectées
        (goals, types des skills, absence de cycle, chunks suffisants).
        """
        lesson = self.get_object()
        result = lesson_publication_checks(lesson)
        if not result['ready']:
            return Response(
                {
                    'detail': "Publication refusée : la leçon ne respecte pas les règles de publication.",
                    'conceptual_count': lesson.goals.filter(goal_type=Goal.GoalType.CONCEPTUAL).count(),
                    'operational_count': lesson.goals.filter(goal_type=Goal.GoalType.OPERATIONAL).count(),
                    **result,
                },
                status=400,
            )
        lesson.is_published = True
        lesson.save()
        return Response(LessonDetailSerializer(lesson).data)


class GoalViewSet(TeacherOwnContentMixin, viewsets.ModelViewSet):
    owner_path = 'lesson__unit__created_by'
    parent_fields = ('lesson',)
    queryset = Goal.objects.select_related('lesson').all()
    serializer_class = GoalSerializer
    permission_classes = [IsTeacherOrAdminOrReadOnly]
    filterset_fields = ['lesson', 'goal_type']


class IsSystemAdmin(permissions.BasePermission):
    """Administrateur du système (rôle admin) ou superutilisateur Django."""

    def has_permission(self, request, view):
        user = request.user
        return bool(user and user.is_authenticated and (user.is_superuser or user.role == User.Role.ADMIN))


class StageLevelImportView(APIView):
    """
    POST /api/curriculum/import/            (multipart, champ « file »)
    POST /api/curriculum/import/?dry_run=1  -> aperçu, rien n'est enregistré
    (ancienne adresse conservée : /api/curriculum/import/stages-levels/)

    Importe les étapes (feuille « المراحل »), les niveaux (« السنوات ») et les
    matières (« المواد ») d'un fichier .xlsx. Étape / niveau retrouvés par leur
    code, matière par (niveau, nom) : créés s'ils n'existent pas, mis à jour
    sinon. Tout ou rien.
    Réponse 200 si tout est bon, 400 avec `errors` sinon (feuille, ligne, champ).
    """
    permission_classes = [IsSystemAdmin]
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request):
        from .excel_import import ExcelImportError, import_curriculum

        file = request.FILES.get('file')
        if file is None:
            return Response({'detail': 'Fichier manquant (champ « file »).'}, status=status.HTTP_400_BAD_REQUEST)
        dry_run = str(request.query_params.get('dry_run', request.data.get('dry_run', ''))).lower() in ('1', 'true', 'yes')
        try:
            result = import_curriculum(file, dry_run=dry_run)
        except ExcelImportError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(result, status=status.HTTP_200_OK if result['ok'] else status.HTTP_400_BAD_REQUEST)


class StageLevelTemplateView(APIView):
    """GET /api/curriculum/import/template/ -> modèle .xlsx (3 feuilles, avec les données actuelles)."""
    permission_classes = [IsSystemAdmin]

    def get(self, request):
        from .excel_import import template_workbook

        response = HttpResponse(
            template_workbook(),
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        )
        response['Content-Disposition'] = 'attachment; filename="curriculum.xlsx"'
        return response


class CurriculumExportView(APIView):
    """
    GET /api/curriculum/export/ -> .xlsx des المراحل، السنوات et المواد actuels
    (administrateur). Même format que l'import : modifiable puis réimportable.
    """
    permission_classes = [IsSystemAdmin]

    def get(self, request):
        from django.utils import timezone
        from .excel_import import export_workbook

        response = HttpResponse(
            export_workbook(),
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        )
        filename = f"curriculum-{timezone.localdate():%Y-%m-%d}.xlsx"
        response['Content-Disposition'] = f'attachment; filename="{filename}"'
        response['Access-Control-Expose-Headers'] = 'Content-Disposition'
        return response
