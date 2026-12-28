# FATIN — Backend : récapitulatif des ajouts

Ce document décrit ce qui a été ajouté au backend Django (`Ed-Tech`) pour :

- le moteur d'apprentissage ;
- le rôle de l'enseignant (classes, suivi, confirmation, alertes) ;
- le rattrapage des élèves arrivés en retard ;
- la création d'élèves par l'enseignant ;
- l'import Excel du programme ;
- les unités réservées à une classe.

Pour chaque fonctionnalité, il donne les API, leur déroulement et la manière de tester.

> Toutes les URL sont relatives à `http://127.0.0.1:8000`.
> Sauf mention contraire, chaque appel envoie `Authorization: Bearer <access>`.

### Les API principales, décrites en détail
| Besoin | API | Section |
|---|---|---|
| L'enseignant crée des élèves dans sa classe, avec l'étape et le niveau | `POST /api/auth/classrooms/{id}/create-students/` | §3.1 |
| Définir le ou les niveaux qu'enseigne un enseignant | `POST /api/auth/register/`, `PATCH /api/auth/teacher-profiles/{id}/`, `PATCH /api/auth/users/{id}/` | §3.2 |
| Importer la liste des étapes, niveaux et matières (Excel) | `GET /api/curriculum/import/template/`, `POST /api/curriculum/import/` | §7 |
| Exporter les étapes, niveaux et matières (Excel) | `GET /api/curriculum/export/` | §7 |
| Unité destinée à une classe (matière + classe) | `POST /api/curriculum/units/` avec `classrooms` | §8 |
| L'enseignant crée, modifie ou supprime sa classe | `POST/PATCH/DELETE /api/auth/classrooms/` | §3.3 |
| Chaque enseignant ne voit que son contenu (« محتواي ») | `/api/curriculum/units|lessons|goals/`, `/api/skills/skills|chunks|prerequisites/`, `GET /api/curriculum/units/next_code/` | §8 bis |

---

## 1. Lancer le projet

### Installation
```bash
cd Ed-Tech
pip install -r requirements.txt      # openpyxl==3.1.2 a été ajouté (import Excel)
python manage.py migrate
python manage.py createsuperuser      # facultatif, pour /admin
python manage.py runserver
```

- **Base de données** : `project/settings.py` utilise actuellement SQLite (`db.sqlite3`). Le bloc PostgreSQL piloté par `DB_HOST` est en commentaire.
- **Documentation interactive** : `/api/docs/` (Swagger) et `/api/redoc/`.
- **Administration Django** : `/admin/`.

### Migrations ajoutées
| Application | Migration | Contenu |
|---|---|---|
| users | `0004_teacherprofile_levels` | `TeacherProfile.levels` (M2M vers `Level`), rempli à partir des classes existantes |
| users | `0005_classroom_current_week` | `Classroom.current_week` (semaine où en est la classe) |
| users | `0006_one_classroom_per_student` | Nettoyage : un élève ne garde que sa classe la plus récente ; wilaya, école et niveau sont alignés sur cette classe |
| assessment | `0010_enginesettings_catchup_threshold_catchupplan_and_more` | `EngineSettings.catchup_threshold`, `CatchUpPlan`, `CatchUpItem` |
| curriculum | `0005_unit_classrooms` | `Unit.classrooms` (classes destinataires d'une unité) |

> Si une page renvoie une 500 du type `no such column: users_classroom.current_week`, la base n'est pas à jour : faites une sauvegarde de `db.sqlite3`, puis lancez `python manage.py migrate`.

### Lancer les tests
```bash
DB_HOST= python manage.py test users assessment skills curriculum analytics --noinput
```
- **Résultat attendu** : tous les tests passent.
- **Important** : `DB_HOST=` force SQLite. Ne lancez jamais les tests sur la base PostgreSQL distante.

### Base de test manuelle (sans toucher `db.sqlite3`)
| Commande | Effet |
|---|---|
| `python scripts/manual_test/seed.py` | Crée ou réinitialise `test_db.sqlite3` : comptes `prof_test`, `prof_autre`, `eleve_test1`, `eleve_test2` (mot de passe `Test1234!`), une classe `TEST-…` et un lien de prérequis |
| `python scripts/manual_test/smoke.py` | Rejoue automatiquement les scénarios moteur et enseignant (39 vérifications) |
| `python scripts/manual_test/answers.py <skill_id>` | Affiche les bonnes réponses d'une skill, pour répondre juste ou faux exprès |

### Collection Postman
Importez `postman/FATIN_Tests_Enseignant_Moteur.postman_collection.json` et l'environnement `postman/FATIN_Local.postman_environment.json`.

### Obtenir un jeton
```http
POST /api/auth/login/
{ "username": "sarah_teacher", "password": "..." }
→ 200 { "access": "...", "refresh": "...", "user": {...} }
```

---

## 2. Moteur d'apprentissage (règles)

Fichiers : `assessment/decision.py`, `assessment/views.py`, `assessment/catchup.py`.

### Règles
1. **Une skill non maîtrisée renvoie l'élève aux exercices**, quel que soit le type d'erreur : nouveau groupe d'exercices, puis intervention et vérification.
2. **Si tous les exercices d'un groupe sont faux**, l'élève est renvoyé au **prérequis** de la skill.
2 bis. **Si l'élève a fait tous les exercices de la skill sans la maîtriser**, il est renvoyé **automatiquement au prérequis** (motif : « أنهيت جميع تمارين هذه المهارة دون إتقانها… »). Quand le prérequis est maîtrisé, il revient sur la skill avec un nouveau cycle d'exercices. S'il n'y a aucun prérequis non maîtrisé, il recommence les exercices et l'enseignant reçoit `NO_PREREQ`.
3. **L'élève peut passer le prérequis** et aller vers une autre skill. Le retour est alors marqué `skipped`. S'il revient plus tard sur la skill, un nouveau cycle commence.
4. **Les prérequis ne verrouillent pas les skills** : une skill reste ouverte même si son prérequis n'est pas maîtrisé.
5. **Chaînage limité** : au-delà de `max_prereq_depth` retours en chaîne, il n'y a plus de nouveau retour et l'alerte `PREREQ_CHAIN` est envoyée à l'enseignant. S'il n'existe aucun prérequis adapté, l'alerte est `NO_PREREQ`.

### Réglages (`EngineSettings`, modifiables dans l'admin)
| Champ | Défaut | Rôle |
|---|---|---|
| `low_threshold` | 0.50 | Seuil bas |
| `high_threshold` | 0.80 | Maîtrise normale |
| `catchup_threshold` | 0.70 | Maîtrise en rattrapage (contrainte : low < catchup ≤ high) |
| `required_correct_streak` | 3 | Série de bonnes réponses exigée |
| `min_attempts` | 4 | Tentatives minimales avant de déclarer la maîtrise |
| `group_size` | 5 | Taille d'un groupe d'exercices |
| `max_prereq_depth` | 2 | Profondeur maximale des retours au prérequis |
| `reject_reason_min_chars` | 10 | Longueur minimale du motif quand l'enseignant refuse une maîtrise |

### API de l'élève
| Méthode | Endpoint | Corps | Effet |
|---|---|---|---|
| GET | `/api/students/{id}/next-action/?skill=<id>` | — | Prochain contenu (règle, exemple, exercice, intervention, vérification) ou redirection vers le prérequis |
| POST | `/api/students/{id}/answer/` | `{"chunk_id", "answer", "time_taken"}` | Corrige la réponse côté serveur ; à la fin du groupe, évalue et décide |
| POST | `/api/students/{id}/skip-prerequisite/` | `{"skill": <id de la skill d'origine>}` | Passe le prérequis |
| GET | `/api/students/{id}/home/` | — | Accueil de l'élève, avec en plus `catch_up` (sa liste de rattrapage) |

**Réponse de redirection** (`next-action`, quand tout le groupe est faux) :
```json
{
  "action": "redirect_to_prerequisite",
  "previous_skill": { "id": 504, "code": "...", "mastery": 0.0, "attempts": 5 },
  "new_skill": { "id": 503, "code": "...", "name": "..." },
  "can_skip": true,
  "alternative_skill": { "id": 505, "name": "..." }
}
```

**Réponse de `skip-prerequisite`** :
```json
{ "skipped": true, "skipped_prerequisite": {...}, "skill": {...}, "next_skill": {...} }
```
- Erreur **400** si `skill` est absent.
- Erreur **400** avec `code: "no_active_return"` s'il n'y a aucun retour en cours.

### Déroulement
```
next-action → exercices (groupe de 5) → answer × 5
   ├─ maîtrisée (≥ 80 %, ou 70 % en rattrapage) → skill suivante
   ├─ non maîtrisée, au moins 1 juste           → nouveau groupe, intervention, vérification
   ├─ tous les exercices de la skill faits, non maîtrisée → redirect_to_prerequisite
   └─ 5/5 faux                                  → next-action renvoie redirect_to_prerequisite
          ├─ l'élève travaille le prérequis → une fois maîtrisé, retour à la skill
          └─ skip-prerequisite              → autre skill (alternative_skill)
```

---

## 3. Classes et rôle de l'enseignant

Fichiers : `users/models.py`, `users/classrooms.py` (règles et signaux), `users/views.py`, `users/serializers.py`, `users/admin.py`.

### Règles d'appartenance (vérifiées partout : API, admin Django, code)
- **Un élève est dans une seule classe.** L'ajouter à une autre classe le **transfère** (signal `m2m_changed`). Il prend alors la wilaya, l'école et le niveau de sa nouvelle classe.
- **Une classe a un seul enseignant.** Un deuxième est refusé avec « Une classe n'a qu'un seul enseignant. ». Le contrôle se fait par l'API, le formulaire admin et le signal `pre_add`.
- **Un enseignant ne voit que ses classes et ses élèves.** Une classe d'un autre enseignant renvoie 404 ; un élève qu'il ne suit pas renvoie 403.
- **Transferts** :
  - l'enseignant peut déplacer un élève **entre ses propres classes** ;
  - seul l'administrateur peut transférer un élève depuis la classe d'un autre enseignant.
- **Wilaya** : la wilaya d'un élève est celle de sa classe. `PATCH /api/auth/users/{id}/` avec une autre wilaya renvoie 400 ; il faut changer l'élève de classe.
- **Unités** : elles sont rattachées au **niveau**. L'élève voit les unités de son niveau ; l'enseignant ne gère que les élèves de sa classe.
- **Niveaux de l'enseignant** : `TeacherProfile.levels` liste les niveaux qu'il enseigne, un ou plusieurs.

### API des classes (`/api/auth/classrooms/`)
| Méthode | Endpoint | Corps | Effet |
|---|---|---|---|
| GET | `/api/auth/classrooms/` | — | Classes de l'enseignant (toutes pour l'admin). Champs : `stage`, `stage_name`, `level`, `level_name`, `current_week`, `calendar_week`, `open_alerts`… |
| POST | `/api/auth/classrooms/` | Enseignant : `{name, level, school?}`. Admin : `{name, level, school, wilaya, teachers:[id], students:[ids]}` | Création : l'enseignant crée **sa** classe (voir §3.3) ; l'admin crée n'importe quelle classe, avec au plus 1 enseignant |
| GET/PATCH/DELETE | `/api/auth/classrooms/{id}/` | — | Lecture ; modification ; suppression. L'enseignant n'agit que sur ses classes et ne supprime qu'une classe vide |
| GET | `/api/auth/classrooms/{id}/students/` | — | Élèves de la classe |
| GET | `/api/auth/classrooms/{id}/dashboard/` | — | Élèves, alertes ouvertes et « صورة القسم » (skills difficiles, répartition des erreurs) |
| PATCH | `/api/auth/classrooms/{id}/week/` | `{"current_week": 5}` (de 1 à 52, ou `null` pour suivre le calendrier) | Fixe la semaine où en est la classe |
| POST | `/api/auth/classrooms/{id}/certify-all/?unit=<id>` | — | « تأكيد الكل » : confirme toutes les skills maîtrisées qui ne sont pas encore attestées. Réponse : `{classroom, unit, confirmed}` |
| POST | `/api/auth/classrooms/{id}/create-students/` | voir §3.1 | L'enseignant crée ses élèves |
| POST | `/api/auth/classrooms/{id}/add-students/` | `{"students": [ids]}` | Ajoute ou transfère des élèves (chacun quitte son ancienne classe) |
| POST | `/api/auth/classrooms/{id}/remove-students/` | `{"students": [ids]}` | Retire des élèves de la classe |

### 3.1 `POST /api/auth/classrooms/{id}/create-students/`
**Qui** : l'enseignant de la classe, ou un administrateur.

**Corps** :
```json
{
  "stage": 8,
  "level": 18,
  "students": [
    { "first_name": "Mohamed", "last_name": "Salem", "username": "mohamed_5a",
      "password": "Eleve123!", "email": "mohamed@example.com", "phone_number": "22233344" },
    { "first_name": "Aicha", "username": "aicha_5a", "password": "Eleve123!" }
  ]
}
```

| Champ | Obligatoire | Règle |
|---|---|---|
| `stage` | oui | Id de l'étape (`GET /api/curriculum/stages/`) |
| `level` | oui | Id du niveau. Il doit **appartenir à `stage`** et **être le niveau de la classe** |
| `students[].first_name` | oui | |
| `students[].username` | oui | Unique dans l'application (sans tenir compte de la casse) et dans la liste |
| `students[].password` | oui | Règles Django : au moins 8 caractères, pas trop courant, pas uniquement des chiffres |
| `students[].last_name`, `phone_number` | non | |
| `students[].email` | non | Unique s'il est fourni. Sinon, l'adresse interne `username@eleves.fatin.local` est utilisée |

La wilaya, l'école, le rôle (`student`) et la classe sont **déduits de la classe**.

**Réponse 201** :
```json
{
  "classroom": { "id": 1, "name": "5A", "stage": 8, "stage_name": "الابتدائي",
                 "level": 18, "level_name": "السنة الخامسة ابتدائي", "school": "...", "current_week": null },
  "created": [
    { "id": 17, "username": "aicha_5a", "first_name": "Aicha", "last_name": "",
      "email": "aicha_5a@eleves.fatin.local", "wilaya": 2,
      "stage": 8, "stage_name": "الابتدائي", "level": 18, "level_name": "السنة الخامسة ابتدائي" }
  ]
}
```

**Erreurs (tout ou rien : aucun compte n'est créé en cas d'erreur)** :
| Code | Cas |
|---|---|
| 400 | `{"students": [{}, {"username": ["Ce nom d'utilisateur existe déjà."]}]}` : une entrée par élève, dans l'ordre envoyé |
| 400 | « Le même nom d'utilisateur apparaît deux fois. » ou « Le même email apparaît deux fois. » |
| 400 | `{"level": ["Ce niveau n'appartient pas à cette étape."]}` ou `["Ce niveau n'est pas celui de la classe."]` |
| 400 | `stage`, `level` ou `students` manquant ; liste vide |
| 401 / 403 / 404 | Non connecté / élève ou parent / classe inexistante ou d'un autre enseignant |

**Déroulement** :
1. Vérifie les données.
2. Crée les `User` (rôle élève, wilaya et école de la classe).
3. Crée les `StudentProfile` avec le niveau envoyé.
4. Ajoute les élèves à la classe.
5. Les élèves peuvent se connecter tout de suite, et ils apparaissent dans « طلابي ».

### 3.2 Niveaux enseignés par l'enseignant (`TeacherProfile.levels`)
Un enseignant peut enseigner **un ou plusieurs niveaux** (`levels` = liste d'ids de `Level`). Trois API permettent de les fixer.

**a) À l'inscription : `POST /api/auth/register/`** (sans jeton)
```json
{
  "username": "prof_demo", "email": "prof_demo@example.com",
  "password": "Prof-2026!", "password_confirm": "Prof-2026!",
  "first_name": "Mariem", "last_name": "Ahmed",
  "role": "teacher",
  "levels": [18, 19]
}
```
Réponse **201** : `access`, `refresh` et `user`, dont le profil enseignant :
```json
"teacher_profile": {
  "id": 4, "user": 18, "qualification": "", "subjects": "", "years_of_experience": 0,
  "levels": [18],
  "levels_detail": [{ "id": 18, "name": "السنة الخامسة ابتدائي" }]
}
```

**b) Par l'enseignant lui-même : `PATCH /api/auth/teacher-profiles/{id}/`**
```json
{ "levels": [18] }
```
Réponse **200** : le profil complet (`levels`, `levels_detail`). `levels: []` vide la liste.

**c) Par l'administrateur : `PATCH /api/auth/users/{id}/`**
```json
{ "levels": [18, 19] }
```
Réponse **200** : l'utilisateur avec `teacher_profile.levels` et `levels_detail` mis à jour. Sur cette même API, la wilaya d'un **élève** ne peut pas être changée : elle suit sa classe (400 « La wilaya d'un élève est celle de sa classe… »).

| Erreur | Cas |
|---|---|
| 400 `{"levels": ["معرف العنصر \"99\" غير صالح - العنصر غير موجود."]}` | Niveau inexistant |
| 404 | Un enseignant qui vise le profil d'un autre enseignant (il ne voit que le sien) |

Les niveaux enseignés servent à l'information et au filtrage dans l'administration. C'est l'appartenance à une **classe** (un seul enseignant par classe) qui donne accès aux élèves.

### 3.3 L'enseignant crée et gère sa classe
**Créer : `POST /api/auth/classrooms/`**
```json
{ "name": "5A", "level": 18, "school": "مدرسة النور" }
```
| Champ | Obligatoire | Règle |
|---|---|---|
| `name` | oui | Unique parmi ses classes du même niveau (sans tenir compte de la casse ni des espaces) |
| `level` | oui | N'importe quel niveau (choisi dans `GET /api/curriculum/stages/` puis `GET /api/curriculum/levels/?stage=<id>`, lisibles par l'enseignant). Il est ajouté automatiquement à ses niveaux enseignés (`TeacherProfile.levels`), à la création comme à la modification |
| `school` | non | Par défaut, l'école de l'enseignant |
| `teachers`, `students`, `wilaya` | — | **Ignorés** s'ils sont envoyés. L'enseignant devient le **seul enseignant** de la classe, la classe prend **sa wilaya**, et les élèves s'ajoutent ensuite (`create-students` / `add-students`) |

**Réponse 201** : la classe complète, par exemple `{"id": 3, "name": "5A", "stage": 8, "stage_name": "الابتدائي", "level": 18, "level_name": "...", "school": "مدرسة النور", "wilaya": 2, "teachers": [<id de l'enseignant>], "students": [], "students_count": 0, ...}`.

**Modifier : `PATCH /api/auth/classrooms/{id}/`** avec `{"name"?, "school"?, "level"?, "is_active"?}`. Le **niveau** ne peut changer que si la classe est **vide**.

**Supprimer : `DELETE /api/auth/classrooms/{id}/`** renvoie 204 si la classe est **vide**. Sinon, 400 : les élèves doivent d'abord être transférés ou retirés.

| Erreur | Cas |
|---|---|
| 400 `{"name": ["Vous avez déjà une classe avec ce nom pour ce niveau."]}` | Doublon |
| 400 `{"name": ["Le nom de la classe est obligatoire."]}` | Nom vide |
| 400 `{"level": ["Impossible de changer le niveau d'une classe qui a des élèves : ..."]}` | Changement de niveau avec des élèves |
| 400 `{"detail": "La classe a encore des élèves : ..."}` | Suppression d'une classe non vide |
| 404 | Classe d'un autre enseignant |

**Déroulement** :
1. `POST /classrooms/` crée la classe.
2. `POST /classrooms/{id}/create-students/` y crée les élèves.
3. Facultatif : `PATCH /classrooms/{id}/week/`.
4. L'enseignant importe ensuite ses unités pour cette classe (§8).

**Tests** : `users.tests.TeacherCreatesOwnClassroomTests` (création, seul enseignant, wilaya, niveaux, nom en double, modification, suppression).

---

## 4. Suivi d'un élève par l'enseignant

Fichiers : `analytics/views.py`, `assessment/teacher.py`.

| Méthode | Endpoint | Corps | Effet |
|---|---|---|---|
| GET | `/api/analytics/students/{sid}/skills/` | — | Skills de l'élève, avec niveau de maîtrise, étape d'intervention, série en cours et attestation |
| GET | `/api/analytics/students/{sid}/skills/{skid}/certification/` | — | Attestation actuelle et historique complet (la plus récente d'abord) |
| POST | `/api/analytics/students/{sid}/skills/{skid}/certification/` | `{"value": "confirmed"}` ou `{"value": "rejected", "reason": "≥ 10 caractères"}` | Confirme ou refuse la maîtrise. Le motif du refus est visible par le parent |
| POST | `/api/analytics/students/{sid}/skills/{skid}/confirm-mastery/` | `{"note": "..."}` | Raccourci conservé, équivalent à `confirmed` |
| GET | `/api/analytics/students/{sid}/skills/{skid}/answers/` | — | Réponses de l'élève sur la skill (« الإجابات ») |

**Déroulement** :
1. L'enseignant ouvre « طلابي » (`dashboard`) et choisit un élève (`skills/`).
2. Il ouvre une skill pour voir l'historique et les réponses.
3. Il **confirme** ou **refuse** la maîtrise, avec un motif. Pour toute la classe, il peut utiliser `certify-all`.

---

## 5. Alertes enseignant (`/api/alerts/`)

| Code | Déclencheur |
|---|---|
| `NO_PREREQ` | L'élève a épuisé les exercices et il n'existe aucun prérequis adapté |
| `PREREQ_CHAIN` | Le retour en chaîne vers les prérequis a atteint `max_prereq_depth` |
| `BEHIND_CLASS` | Élève en retard sur la semaine de la classe |
| `LESSON_BLOCKED` | Leçon bloquée depuis un moment |
| `PLACEMENT_DONE` | L'élève a terminé son test de rattrapage (`data` : plan, skills_done, class_week) |

| Méthode | Endpoint | Corps | Effet |
|---|---|---|---|
| GET | `/api/alerts/?status=open\|closed&code=&student=&skill=` | — | Alertes de l'enseignant (ses élèves uniquement) |
| GET | `/api/alerts/{id}/` | — | Détail d'une alerte |
| PATCH | `/api/alerts/{id}/` | `{"status": "closed", "note": "..."}` ou `{"status": "open"}` | Ferme ou rouvre une alerte |

---

## 6. Rattrapage des élèves arrivés en retard (« اختبار الاستدراك »)

Fichiers : `assessment/catchup.py`, `assessment/models.py` (`CatchUpPlan`, `CatchUpItem`), `assessment/views.py`.

### Principe
- L'enseignant envoie à un élève les skills **des semaines passées de la classe** qu'il ne maîtrise pas encore.
- L'élève les travaille avec **le même moteur**. Seule la maîtrise exigée change : **70 %** (`catchup_threshold`) au lieu de 80 %.
- Une skill non maîtrisée **reste dans la liste de rattrapage** de l'élève.
- La semaine de la classe est `Classroom.current_week`. Si elle est vide, c'est la semaine du calendrier scolaire (`AcademicYear.current_week()`).

> Avec des groupes de 5 exercices, 70 % et 80 % reviennent au même (il faut 4/5 dans les deux cas). L'écart n'apparaît qu'avec d'autres tailles de groupe : par exemple, 3/4 = 75 % suffit en rattrapage mais pas normalement.

### API
| Méthode | Endpoint | Corps | Effet |
|---|---|---|---|
| GET | `/api/students/{id}/catch-up/proposal/?week=5` | — | Skills des semaines précédant `week` qui ne sont pas maîtrisées, regroupées par unité (`already_in_catch_up` indiqué) |
| POST | `/api/students/{id}/catch-up/` | `{"skills": [ids], "week": 5, "classroom": id, "note": "..."}` | Envoie le test (201). Erreurs `no_skills` et `nothing_to_catch_up` |
| GET | `/api/students/{id}/catch-up/` | — | Liste ouverte (`items`) et tests envoyés (`plans`, avec `progress {done, total}`) |
| DELETE | `/api/students/{id}/catch-up/{plan_id}/` | — | Annule un test (erreur `closed` s'il est déjà terminé) |

### Déroulement
```
Enseignant : PATCH classrooms/{id}/week/ (facultatif)
          → GET catch-up/proposal/ → POST catch-up/  (plan « sent »)
Élève      : home → carte « الاستدراك » → travaille chaque skill (seuil 70 %)
          → 1re évaluation : plan « in_progress »
          → skill maîtrisée : item « done »
          → toutes les skills faites : plan « done » + alerte PLACEMENT_DONE à l'enseignant
```

---

## 7. Import Excel du programme (administrateur)

Fichiers : `curriculum/excel_import.py`, `curriculum/views.py`, `curriculum/urls.py`.

**Qui** : rôle `admin` ou superutilisateur Django. Un enseignant ou un admin régional reçoit 403.

### Format du fichier (.xlsx, 3 feuilles, chacune facultative)
| Feuille | Colonnes (obligatoires en gras) | Ligne retrouvée par |
|---|---|---|
| « المراحل » | **code**, **name**, order_index, description | `code` |
| « السنوات » | **stage_code**, **code**, **name**, order_index, description | `code` |
| « المواد » | **level_code**, **name**, description, color (#RRGGBB), icon, is_active (1/0, نعم/لا, oui/non) | (`level_code`, `name`) |

- Les en-têtes sont acceptés en arabe, en français ou en anglais.
- Une ligne trouvée est **mise à jour**, sinon elle est **créée**. **Rien n'est supprimé**.
- **Tout ou rien** : à la première erreur, rien n'est enregistré et la réponse liste les erreurs `{sheet, row, field, message}`. Exemples d'erreurs :
  - champ obligatoire manquant ;
  - code en double ;
  - étape ou niveau inconnu ;
  - ordre qui n'est pas un nombre entier ;
  - couleur invalide.
- **Matières** : une couleur, une icône ou un état vide **garde la valeur actuelle**. À la création, les valeurs par défaut sont `#1B7F5C`, `book` et active.
- **Renommer une matière** se fait dans l'arbre du programme : dans le fichier, un nouveau nom crée une nouvelle matière.
- **Limites** : 5 Mo et 2000 lignes par feuille.

### API
| Méthode | Endpoint | Effet |
|---|---|---|
| GET | `/api/curriculum/import/template/` | Modèle `curriculum.xlsx` rempli avec les données actuelles (lignes d'exemple si une feuille est vide) |
| GET | `/api/curriculum/export/` | **Export** `curriculum-AAAA-MM-JJ.xlsx` : les données actuelles seulement, même format (3 feuilles المراحل / السنوات / المواد), triées par ordre. Réimportable tel quel (0 création, 0 modification). Admin seul : 401 sans jeton, 403 pour un enseignant |
| POST | `/api/curriculum/import/?dry_run=1` | Aperçu (multipart, champ `file`) : rien n'est enregistré |
| POST | `/api/curriculum/import/` | Import réel |

Les anciennes adresses `/api/curriculum/import/stages-levels/` et `…/template/` restent disponibles.

**Requête** : `Content-Type: multipart/form-data`, un seul champ **`file`** (le fichier `.xlsx`). Le paramètre `dry_run` peut aussi être passé dans le formulaire.

**Exemple de fichier** :
- « المراحل » : `PRIM | الابتدائي | 1` et `COLX | الإعدادي | 2` ;
- « السنوات » : `COLX | COLX-1 | الأولى إعدادي | 1` ;
- « المواد » : `COLX-1 | العلوم | #E0A526 | flask | 1`.

**Réponse 200** (aperçu ou import réussi) :
```json
{
  "dry_run": true,
  "ok": true,
  "stages":   { "created": 2, "updated": 0, "unchanged": 0, "rows": [
                  { "row": 2, "code": "PRIM", "name": "الابتدائي", "action": "created" },
                  { "row": 3, "code": "COLX", "name": "الإعدادي", "action": "created" } ] },
  "levels":   { "created": 1, "updated": 0, "unchanged": 0, "rows": [
                  { "row": 2, "code": "COLX-1", "name": "الأولى إعدادي", "action": "created", "stage_code": "COLX" } ] },
  "subjects": { "created": 1, "updated": 0, "unchanged": 0, "rows": [
                  { "row": 2, "code": "", "name": "العلوم", "action": "created", "level_code": "COLX-1" } ] },
  "errors": []
}
```
- `action` vaut `created`, `updated` ou `unchanged`.
- `row` est le numéro de ligne dans Excel.

**Réponse 400** (au moins une erreur : rien n'est enregistré). Même structure, avec `"ok": false` et la liste des erreurs :
```json
"errors": [
  { "sheet": "المواد", "row": 3, "field": "level_code", "message": "Niveau inconnu : « ZZZ »." },
  { "sheet": "المواد", "row": 3, "field": "color", "message": "Couleur invalide : format #RRGGBB (ex. #1B7F5C)." }
]
```

**Autres erreurs** :
| Code | Cas |
|---|---|
| 400 `{"detail": ...}` | Fichier manquant ; ce n'est pas un `.xlsx` ; fichier illisible ; aucune feuille reconnue ; plus de 5 Mo ou plus de 2000 lignes |
| 401 / 403 | Non connecté / l'utilisateur n'est pas administrateur |

**Déroulement** :
1. Télécharger le modèle (`template/`).
2. Remplir ou modifier le fichier.
3. Envoyer avec `?dry_run=1` et lire `rows` et `errors`.
4. Corriger le fichier jusqu'à `ok: true`.
5. Renvoyer sans `dry_run` pour enregistrer.

```bash
curl -H "Authorization: Bearer $TOKEN" -o curriculum.xlsx http://127.0.0.1:8000/api/curriculum/import/template/
curl -H "Authorization: Bearer $TOKEN" -F "file=@curriculum.xlsx" "http://127.0.0.1:8000/api/curriculum/import/?dry_run=1"
curl -H "Authorization: Bearer $TOKEN" -F "file=@curriculum.xlsx" http://127.0.0.1:8000/api/curriculum/import/
curl -H "Authorization: Bearer $TOKEN" -o export.xlsx http://127.0.0.1:8000/api/curriculum/export/
```

Tests : `curriculum.tests.StageLevelExcelImportTestCase.test_export_current_data_then_reimport_unchanged` et `test_export_of_empty_curriculum_has_headers_only`.

---

## 8. Unités réservées à une classe (matière + classe)

Fichiers : `curriculum/models.py` (`Unit.classrooms`), `curriculum/serializers.py`, `assessment/path.py`, `assessment/catchup.py`, `assessment/views.py`.

### Règle de visibilité
| `Unit.classrooms` | Qui voit l'unité |
|---|---|
| vide | **Tous les élèves du niveau** de la matière (comportement d'avant, par exemple pour les unités importées par l'administrateur) |
| une ou plusieurs classes | **Seulement les élèves de ces classes**. Les élèves des autres classes, même du même niveau, ne la voient nulle part : parcours, accueil, carte des skills, séance, rattrapage, retour au prérequis |

Pour les élèves de la classe, les leçons s'ouvrent **semaine par semaine**, avec la règle habituelle : la semaine 2 s'ouvre quand toutes les leçons de la semaine 1 sont terminées. La semaine ouverte d'un élève ne tient compte que des unités qu'il voit.

### API : `POST /api/curriculum/units/` (et `PATCH /api/curriculum/units/{id}/`)
C'est l'appel que fait l'écran d'import de l'enseignant. Ensuite viennent les leçons (`/api/curriculum/lessons/`, avec `week`), les objectifs, les skills, les chunks, les prérequis (`/api/skills/prerequisites/`), puis la publication.
```json
{
  "subject": 18,
  "classrooms": [1],
  "code": "U77",
  "title": "الكسور",
  "order_index": 7
}
```
Réponse **201** (extrait) :
```json
{
  "id": 37, "code": "U77", "title": "الكسور",
  "subject": { "id": 18, "name": "الرياضيات", "level_name": "السنة الخامسة ابتدائي", ... },
  "is_published": false,
  "classrooms": [1],
  "classrooms_detail": [{ "id": 1, "name": "5A" }]
}
```
| Erreur | Cas |
|---|---|
| 400 `{"classrooms": ["Vous n'enseignez pas dans cette classe : 5B."]}` | Un enseignant choisit la classe d'un autre enseignant |
| 400 `{"classrooms": ["Classe d'un autre niveau que la matière : 4A."]}` | La classe n'est pas du niveau de la matière |

- `GET /api/curriculum/units/?classrooms=<id>` filtre les unités d'une classe. La liste renvoie aussi `classrooms` et `classrooms_detail`.
- **Côté élève**, une skill d'une unité réservée à une autre classe renvoie **404** `{"code": "not_in_your_class", "detail": "Ce contenu est réservé à une autre classe."}` sur `next-action` et `answer`, et **404** sur `skill-map?unit=…`.

### Test automatique : `assessment.tests.TeacherUnitForClassroomTestCase`
```bash
DB_HOST= python manage.py test assessment.tests.TeacherUnitForClassroomTestCase --noinput
```

**Mise en place** :
- un niveau « الخامسة » avec deux classes, **5A** (enseignante `sarah`, élève `ali`) et **5B** (enseignant `salem`, élève `mona`) ;
- une unité **U00** sans classe, donc pour tout le niveau.

L'enseignante `sarah` importe l'unité **U05**, en choisissant la matière et la classe 5A, avec **les mêmes appels que le frontend** :
- 2 leçons, en semaine 1 et en semaine 2 ;
- dans chaque leçon, 2 objectifs, avec une skill par objectif ;
- 7 chunks par skill ;
- 1 relation de prérequis à l'intérieur de l'unité ;
- publication des leçons, puis de l'unité.

| Test | Ce qui est vérifié |
|---|---|
| `test_only_the_selected_class_sees_the_unit_by_week` | `ali` (5A) voit U00 et U05. La leçon de semaine 1 est `current` et celle de semaine 2 est `locked` (403 `lesson_locked`, `opens_week: 2`). Quand il a fini la semaine 1, la semaine 2 s'ouvre. `mona` (5B) ne voit que U00 ; sa semaine ouverte ignore U05 ; une skill de U05 renvoie 404 `not_in_your_class`, mais U00 reste accessible ; U05 n'apparaît ni dans sa carte des skills ni dans son accueil |
| `test_imported_prerequisite_relation_works_for_the_class` | La relation importée fonctionne : `ali` répond faux à tout le groupe et est renvoyé au prérequis (`redirect_to_prerequisite`) |
| `test_teacher_can_only_target_own_class_of_the_subject_level` | Classe d'un autre enseignant → 400 ; classe d'un autre niveau → 400 ; rien n'est créé |
| `test_catch_up_proposal_ignores_other_class_units` | Le rattrapage proposé à `mona` ne contient pas les skills de U05 |

Contrôle effectué : si l'on désactive le filtre de visibilité dans `assessment/path.py`, deux de ces tests échouent. Le test détecte donc bien une fuite vers une autre classe.

---

## 8 bis. Chaque enseignant ne voit que son contenu (« محتواي »)

Fichiers :
- `curriculum/ownership.py` : la règle (`TeacherOwnContentMixin`) ;
- `curriculum/views.py`, `skills/views.py` : son application aux viewsets ;
- `assessment/views.py` : activités d'une unité ;
- `analytics/views.py` : performance des unités.

### Règle
- Le contenu d'un enseignant, ce sont **ses unités** (`Unit.created_by` = lui) et **tout ce qu'elles contiennent** : leçons, objectifs, skills, chunks, prérequis.
- **Enseignant** :
  - les listes (`GET`) ne renvoient que son contenu ;
  - le contenu d'un autre enseignant renvoie **404** en lecture, modification, suppression et publication ;
  - **créer** un élément sous le contenu d'un autre renvoie **403** (« Ce contenu appartient à un autre enseignant… »).
- **Administrateur et admin régional** : voient tout, comme avant.
- **Élève** : rien ne change. Ce qu'il voit dépend de son parcours (niveau, classe, semaine, §8).
- Une unité **sans auteur** (créée par l'administration ou dans l'admin Django) n'apparaît dans le contenu d'aucun enseignant. Seul l'administrateur la gère.

| API | Ce que voit l'enseignant |
|---|---|
| `/api/curriculum/units/` | Ses unités |
| `/api/curriculum/lessons/`, `/goals/` | Les leçons et objectifs de ses unités |
| `/api/skills/skills/`, `/chunks/`, `/prerequisites/` | Les skills, chunks et prérequis de ses unités |
| `/api/skills/skills/{id}/prerequisite_candidates/` | Seulement ses skills (un prérequis ne peut pas viser la skill d'un autre enseignant : 403) |
| `/api/assessment/units/{id}/activities/` | Seulement ses unités (sinon 404) |
| `/api/analytics/teacher-dashboard/units-performance/` | Ses unités, plus les unités communes (sans classe) des niveaux de ses classes, c'est-à-dire celles que ses élèves voient |

### Nouveau : `GET /api/curriculum/units/next_code/?prefix=U`
Les codes d'unité sont **uniques dans toute l'application**, mais un enseignant ne voit plus les unités des autres. Cette API donne le **prochain code libre**, sans rien révéler d'autre :
```json
{ "code": "U03" }
```
Les écrans de création manuelle (`StepUnit`) et d'import (`ImportUnitPage`) l'utilisent avant de créer une unité. Les codes des leçons, skills et chunks dérivent du code de l'unité, donc ils restent uniques aussi.

### Tests : `curriculum.tests.TeacherSeesOnlyOwnContentTestCase`
```bash
DB_HOST= python manage.py test curriculum.tests.TeacherSeesOnlyOwnContentTestCase --noinput
```
Deux enseignantes, `sarah` (U01) et `salem` (U02), ont chacune une unité avec leçon, objectif, 2 skills, un chunk et un prérequis.

| Test | Vérifie |
|---|---|
| `test_lists_show_only_own_content` | `sarah` ne voit que son unité, sa leçon, son objectif, ses skills, son chunk et son prérequis ; l'administrateur voit les 2 unités |
| `test_other_teacher_content_is_unreachable` | Pour le contenu de `salem` : lecture, modification, suppression et publication renvoient 404 ; créer une leçon ou un chunk dessous renvoie 403 ; un prérequis vers sa skill renvoie 403 ; les candidats prérequis ne proposent que les skills de `sarah` ; les activités de l'unité de `salem` renvoient 404 |
| `test_next_code_is_unique_across_teachers` | `next_code` renvoie `U03`, car U02 de `salem` compte même s'il est invisible ; `sarah` crée U03 et en est l'auteur |

---

## 9. Administration Django

| Écran | Ajouts |
|---|---|
| Classes | Colonnes enseignant, nombre d'élèves, semaine ; un seul enseignant par classe (erreur du formulaire) ; message listant les élèves transférés depuis une autre classe |
| Profils enseignants | Colonne et filtre « المستويات التي يدرّسها » (sélection horizontale) |
| Réglages du moteur | `catchup_threshold` |
| Rattrapage | `CatchUpPlan` avec ses éléments `CatchUpItem` en ligne |
| Attestations / alertes | `SkillCertification`, `TeacherAlert` |
| Unités | Colonne et filtre « الأقسام » (« كل تلاميذ المستوى » si vide), sélection horizontale des classes |

---

## 10. Fichiers principaux

| Fichier | Rôle |
|---|---|
| `users/classrooms.py` | Règles « une classe par élève » et « un enseignant par classe » (signaux), droits de transfert, synchronisation wilaya, école et niveau |
| `users/views.py`, `users/serializers.py`, `users/urls.py` | Classes (dont la création par l'enseignant : `TeacherClassroomSerializer`), création d'élèves, semaine, `certify-all`, niveaux de l'enseignant |
| `assessment/decision.py`, `assessment/views.py` | Règles du moteur, redirection et passage du prérequis, seuil de rattrapage |
| `assessment/catchup.py` | Service de rattrapage |
| `assessment/teacher.py` | Attestations et alertes |
| `analytics/views.py` | Fiche skills, attestation, réponses, vue de la classe |
| `curriculum/excel_import.py` | Import et modèle Excel |
| `curriculum/models.py`, `curriculum/serializers.py` | `Unit.classrooms` et ses contrôles (classe de l'enseignant, niveau de la matière) |
| `assessment/path.py` | Visibilité des unités par classe (`visible_units`, `unit_is_visible`) |
| `curriculum/ownership.py` | « محتواي » : chaque enseignant ne voit et ne modifie que son contenu |
| `scripts/manual_test/` | `seed.py`, `smoke.py`, `answers.py`, `settings_test.py` |
| `*/tests.py` | Tests automatiques (règles du moteur, enseignant, rattrapage, création d'élèves, import Excel, unités par classe) |
