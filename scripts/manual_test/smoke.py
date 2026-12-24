"""
Teste automatiquement les mises à jour sur la base de TEST (lancer seed.py avant) :
moteur (retour aux exercices, tout faux -> prérequis, passer le prérequis) et
enseignant (classes, fiche skills, confirmation, accès limité à sa classe).

    python scripts/manual_test/smoke.py
"""
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
os.environ['DJANGO_SETTINGS_MODULE'] = 'scripts.manual_test.settings_test'

import django  # noqa: E402
django.setup()

from rest_framework.test import APIClient  # noqa: E402
from skills.models import Chunk  # noqa: E402

IDS = json.loads(Path(__file__).with_name('seed_ids.json').read_text())
PASSWORD = 'Test1234!'
results = []


def check(label, ok, detail=''):
    results.append(ok)
    print(f"  {'✅' if ok else '❌'} {label}" + (f"  —  {detail}" if detail and not ok else ''))


def login(username):
    c = APIClient()
    r = c.post('/api/auth/login/', {'username': username, 'password': PASSWORD}, format='json')
    assert r.status_code == 200, (username, r.status_code, r.data)
    c.credentials(HTTP_AUTHORIZATION=f"Bearer {r.data['access']}")
    return c


def next_action(c, sid, skill):
    return c.get(f'/api/students/{sid}/next-action/', {'skill': skill}).json()


def answer(c, sid, chunk_id, correct):
    chunk = Chunk.objects.get(pk=chunk_id)
    value = chunk.correct_answer if correct else '__reponse_fausse__'
    return c.post(f'/api/students/{sid}/answer/', {'chunk_id': chunk_id, 'answer': value, 'time_taken': 30},
                  format='json').json()


def play_group(c, sid, skill, pattern):
    """Passe règle/exemple puis répond au groupe selon pattern (True = juste). Retourne la dernière réponse."""
    last, i, guard = None, 0, 0
    while i < len(pattern) and guard < 40:
        guard += 1
        step = next_action(c, sid, skill)
        if step.get('action') != 'show_chunk':
            return step
        if step['mode'] == 'learn':
            continue
        last = answer(c, sid, step['chunk']['id'], pattern[i])
        i += 1
        if last.get('evaluation'):
            break
    return last


sid1, sid2 = IDS['student1'], IDS['student2']
A, B, C, D = IDS['skill_a'], IDS['skill_b'], IDS['skill_c'], IDS['skill_d']

print("\n1) Erreurs sans tout rater -> retour aux exercices (élève 2, skill D)")
s2 = login('eleve_test2')
last = play_group(s2, sid2, D, [True, False, False, False, False])
ev = last.get('evaluation') or {}
check("fin de groupe évaluée", bool(ev), last)
check("décision = intervention (pas de prérequis)", last.get('decision') == 'intervention', last.get('decision'))
check("aucune redirection", last.get('redirect') is None)
step = next_action(s2, sid2, D)
check("next-action reste sur la skill (exercices / intervention)",
      step.get('action') == 'show_chunk' and step.get('mode') in ('intervention', 'group'), step.get('mode'))

print("\n2) Tous les exercices faux -> retour au prérequis (élève 1, skill A)")
s1 = login('eleve_test1')
last = play_group(s1, sid1, A, [False] * 5)
check("décision = prerequisite_return", last.get('decision') == 'prerequisite_return', last.get('decision'))
redirect = last.get('redirect') or {}
check("redirection vers le prérequis B", redirect.get('skill', {}).get('id') == B, redirect)
check("can_skip = true", redirect.get('can_skip') is True)
step = next_action(s1, sid1, A)
check("next-action = redirect_to_prerequisite", step.get('action') == 'redirect_to_prerequisite', step.get('action'))
check("alternative_skill proposée", bool(step.get('alternative_skill')), step.get('alternative_skill'))

print("\n3) Passer à une autre skill sans faire le prérequis")
r = s1.post(f'/api/students/{sid1}/skip-prerequisite/', {'skill': A}, format='json')
check("skip-prerequisite = 200", r.status_code == 200, r.json())
check("next_skill renvoyée (≠ A et ≠ B)", (r.json().get('next_skill') or {}).get('id') not in (None, A, B), r.json())
step = next_action(s1, sid1, A)
check("la skill A n'est plus bloquée", step.get('action') == 'show_chunk', step.get('action'))
r = s1.post(f'/api/students/{sid1}/skip-prerequisite/', {'skill': A}, format='json')
check("second skip = 400 no_active_return", r.status_code == 400 and r.json().get('code') == 'no_active_return')

print("\n4) Maîtrise d'une skill (élève 1, skill C, tout juste)")
last = play_group(s1, sid1, C, [True] * 5)
check("mastered_now = true", last.get('mastered_now') is True, last.get('decision'))

print("\n5) Enseignant de la classe (prof_test)")
t = login('prof_test')
rows = t.get('/api/auth/classrooms/').json()
rows = rows.get('results', rows) if isinstance(rows, dict) else rows
check("voit sa classe", [x['id'] for x in rows] == [IDS['classroom']], rows)
data = t.get(f"/api/auth/classrooms/{IDS['classroom']}/students/").json()
check("liste des élèves de la classe", sorted(x['student_id'] for x in data['students']) == sorted([sid1, sid2]))
detail = t.get(f'/api/analytics/students/{sid1}/skills/').json()
skills = {sk['id']: sk for subj in detail['subjects'] for u in subj['units'] for l in u['lessons'] for sk in l['skills']}
check("fiche skills : C maîtrisée, niveau high", skills[C]['status'] == 'mastered' and skills[C]['mastery_level'] == 'high',
      (skills[C]['status'], skills[C]['mastery_level']))
check("fiche skills : C confirmable", skills[C]['teacher_confirmation']['can_confirm'] is True)
check("fiche skills : A a une dernière évaluation", skills[A]['last_evaluation'] is not None)
url = f'/api/analytics/students/{sid1}/skills/{{}}/confirm-mastery/'
r = t.post(url.format(A), {'note': 'test'}, format='json')
check("confirmer A (non maîtrisée) = 400 not_mastered", r.status_code == 400 and r.json().get('code') == 'not_mastered')
r = t.post(url.format(C), {'note': 'vérifié en classe'}, format='json')
check("confirmer C = 200", r.status_code == 200, r.json())
r = t.post(url.format(C), {}, format='json')
check("reconfirmer C = 400 already_confirmed", r.status_code == 400 and r.json().get('code') == 'already_confirmed')
cert = f'/api/analytics/students/{sid1}/skills/{{}}/certification/'
r = t.post(cert.format(A), {'value': 'rejected'}, format='json')
check("refuser A sans raison = 400 reason_required", r.status_code == 400 and r.json().get('code') == 'reason_required')
r = t.post(cert.format(A), {'value': 'rejected', 'reason': 'يخلط بين الآحاد والعشرات'}, format='json')
check("refuser A avec raison = 200", r.status_code == 200 and r.json()['certification']['value'] == 'rejected', r.json())
r = t.post(cert.format(C), {'value': 'rejected', 'reason': 'أجاب بسرعة، أريد التحقق في القسم'}, format='json')
check("changer d'avis sur C (refus) = 200", r.status_code == 200, r.json())
hist = t.get(cert.format(C)).json()['history']
check("historique C = [rejected, confirmed]", [h['value'] for h in hist] == ['rejected', 'confirmed'], hist)
r = t.post(cert.format(C), {'value': 'confirmed', 'reason': 'تحقق في القسم'}, format='json')
check("reconfirmer C après refus = 200", r.status_code == 200, r.json())
r = t.post(f"/api/auth/classrooms/{IDS['classroom']}/certify-all/", {}, format='json')
check("تأكيد الكل = 200", r.status_code == 200, r.json())
ans = t.get(f'/api/analytics/students/{sid1}/skills/{A}/answers/').json()
check("réponses A : liste avec choix et type d'erreur",
      len(ans['answers']) > 0 and all('selected_option' in a and 'error_type' in a for a in ans['answers']), ans)
dash = t.get(f"/api/auth/classrooms/{IDS['classroom']}/dashboard/").json()
check("tableau de bord classe : overview", 'struggling_skills' in dash['overview'] and 'error_distribution' in dash['overview'], dash.keys())
al = t.get('/api/alerts/?status=open').json()
al = al.get('results', al) if isinstance(al, dict) else al
check("liste des alertes accessible", isinstance(al, list), al)
# L'enseignant peut créer sa classe (testé dans users/tests.py) ; ici sans
# nom, pour ne rien laisser dans la base de test.
r = t.post('/api/auth/classrooms/', {'name': '', 'level': 1}, format='json')
check("créer une classe sans nom = 400 (l'enseignant a le droit de créer)", r.status_code == 400, r.status_code)

print("\n6) Autre enseignant (prof_autre, sans classe)")
o = login('prof_autre')
rows = o.get('/api/auth/classrooms/').json()
rows = rows.get('results', rows) if isinstance(rows, dict) else rows
check("ne voit aucune classe", rows == [])
check("fiche skills de l'élève = 403", o.get(f'/api/analytics/students/{sid1}/skills/').status_code == 403)
check("confirmer = 403", o.post(url.format(C), {}, format='json').status_code == 403)
check("historique attestation = 403", o.get(cert.format(C)).status_code == 403)
check("réponses = 403", o.get(f'/api/analytics/students/{sid1}/skills/{A}/answers/').status_code == 403)
check("résumé élève (ancienne API) = 403", o.get(f'/api/analytics/students/{sid1}/summary/').status_code == 403)
check("élèves de la classe = 404", o.get(f"/api/auth/classrooms/{IDS['classroom']}/students/").status_code == 404)

print(f"\nRésultat : {sum(results)}/{len(results)} vérifications OK")
sys.exit(0 if all(results) else 1)
