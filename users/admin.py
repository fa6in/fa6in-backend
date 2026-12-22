"""
users/admin.py
"""

from django import forms
from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as DjangoUserAdmin

from .models import Classroom, User, Wilaya, StudentProfile, TeacherProfile


@admin.register(Wilaya)
class WilayaAdmin(admin.ModelAdmin):
    list_display = ('code', 'name')
    search_fields = ('code', 'name')
    ordering = ('code',)


class StudentProfileInline(admin.StackedInline):
    model = StudentProfile
    can_delete = False
    fk_name = 'user'
    extra = 0
    verbose_name_plural = 'ملف الطالب'


class TeacherProfileInline(admin.StackedInline):
    model = TeacherProfile
    can_delete = False
    fk_name = 'user'
    extra = 0
    verbose_name_plural = 'ملف المعلم'
    filter_horizontal = ('levels',)


@admin.register(User)
class UserAdmin(DjangoUserAdmin):
    model = User
    list_display = (
        'username', 'email', 'first_name', 'last_name',
        'role', 'wilaya', 'is_active', 'is_staff', 'date_joined',
    )
    list_filter = ('role', 'wilaya', 'is_active', 'is_staff')
    search_fields = ('username', 'email', 'first_name', 'last_name', 'phone_number')
    ordering = ('-date_joined',)

    fieldsets = DjangoUserAdmin.fieldsets + (
        (
            'FATIN - Informations complémentaires',
            {
                'fields': (
                    'role', 'wilaya', 'phone_number', 'profile_image',
                    'date_of_birth', 'school',
                )
            },
        ),
    )
    add_fieldsets = DjangoUserAdmin.add_fieldsets + (
        ('FATIN - Informations complémentaires', {'fields': ('email', 'role')}),
    )

    def get_inlines(self, request, obj=None):
        if obj is None:
            return []
        if obj.role == User.Role.STUDENT:
            return [StudentProfileInline]
        if obj.role == User.Role.TEACHER:
            return [TeacherProfileInline]
        return []


@admin.register(StudentProfile)
class StudentProfileAdmin(admin.ModelAdmin):
    list_display = ('user', 'level', 'enrollment_date', 'parent_name', 'parent_phone')
    list_filter = ('level',)
    search_fields = ('user__username', 'user__first_name', 'user__last_name', 'parent_name')
    autocomplete_fields = ('user', 'level')


@admin.register(TeacherProfile)
class TeacherProfileAdmin(admin.ModelAdmin):
    list_display = ('user', 'levels_list', 'qualification', 'years_of_experience')
    list_filter = ('levels',)
    search_fields = ('user__username', 'user__first_name', 'user__last_name', 'subjects')
    autocomplete_fields = ('user',)
    filter_horizontal = ('levels',)

    @admin.display(description='المستويات')
    def levels_list(self, obj):
        return '، '.join(level.name for level in obj.levels.all()) or '—'

    def get_queryset(self, request):
        return super().get_queryset(request).prefetch_related('levels')


class ClassroomAdminForm(forms.ModelForm):
    """Une classe = un seul enseignant ; un élève déjà dans une autre classe y est transféré."""

    class Meta:
        model = Classroom
        fields = '__all__'

    def clean_teachers(self):
        teachers = self.cleaned_data.get('teachers')
        if teachers is not None and teachers.count() > 1:
            raise forms.ValidationError("Une classe n'a qu'un seul enseignant : choisissez-en un seul.")
        return teachers


@admin.register(Classroom)
class ClassroomAdmin(admin.ModelAdmin):
    form = ClassroomAdminForm
    list_display = ('name', 'level', 'teacher_name', 'students_count', 'current_week', 'school', 'wilaya', 'is_active')
    list_filter = ('level', 'wilaya', 'is_active')
    search_fields = ('name', 'school')
    filter_horizontal = ('teachers', 'students')

    @admin.display(description='المعلم')
    def teacher_name(self, obj):
        teacher = obj.teachers.first()
        return (teacher.get_full_name() or teacher.username) if teacher else '—'

    @admin.display(description='التلاميذ')
    def students_count(self, obj):
        return obj.students.count()

    def save_related(self, request, form, formsets, change):
        moved = []
        new_ids = set(form.cleaned_data.get('students', User.objects.none()).values_list('pk', flat=True))
        for student in User.objects.filter(pk__in=new_ids, classrooms__isnull=False).exclude(classrooms=form.instance).distinct():
            moved.append(f"{student.username} ({', '.join(student.classrooms.values_list('name', flat=True))})")
        super().save_related(request, form, formsets, change)
        if moved:
            self.message_user(request, "Transférés depuis leur ancienne classe (un élève n'a qu'une classe) : " + ' ; '.join(moved))
