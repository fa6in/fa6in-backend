"""
analytics/urls.py
"""

from django.urls import path

from .views import (
    ClassDashboardView,
    ConfirmSkillMasteryView,
    SkillAnswersView,
    SkillCertificationView,
    StudentSkillsDetailView,
    StudentErrorAnalysisView,
    ReportsAttentionView,
    ReportsByWilayaView,
    ReportsOverviewView,
    ReportsUsageView,
    StudentSummaryView,
    TeacherDashboardOverviewView,
    TeacherDashboardStudentsProgressView,
    TeacherDashboardUnitsPerformanceView,
)

urlpatterns = [
    path('class-dashboard/', ClassDashboardView.as_view(), name='class-dashboard'),
    path('students/<int:student_id>/skills/', StudentSkillsDetailView.as_view(), name='student-skills-detail'),
    path('students/<int:student_id>/skills/<int:skill_id>/confirm-mastery/', ConfirmSkillMasteryView.as_view(),
         name='student-skill-confirm-mastery'),
    path('students/<int:student_id>/skills/<int:skill_id>/certification/', SkillCertificationView.as_view(),
         name='student-skill-certification'),
    path('students/<int:student_id>/skills/<int:skill_id>/answers/', SkillAnswersView.as_view(),
         name='student-skill-answers'),
    path('students/<int:student_id>/error-analysis/', StudentErrorAnalysisView.as_view(), name='student-error-analysis'),

    # Reports (admin)
    path('reports/', ReportsOverviewView.as_view(), name='reports-overview'),
    path('students/<int:student_id>/summary/', StudentSummaryView.as_view(), name='student-summary'),
    path('reports/usage/', ReportsUsageView.as_view(), name='reports-usage'),
    path('reports/attention/', ReportsAttentionView.as_view(), name='reports-attention'),
    path('reports/by-wilaya/', ReportsByWilayaView.as_view(), name='reports-by-wilaya'),

    # Teacher dashboard
    path('teacher-dashboard/', TeacherDashboardOverviewView.as_view(), name='teacher-dashboard'),
    path('teacher-dashboard/overview/', TeacherDashboardOverviewView.as_view(), name='teacher-dashboard-overview'),
    path('teacher-dashboard/students-progress/', TeacherDashboardStudentsProgressView.as_view(), name='teacher-dashboard-students-progress'),
    path('teacher-dashboard/units-performance/', TeacherDashboardUnitsPerformanceView.as_view(), name='teacher-dashboard-units-performance'),
]
