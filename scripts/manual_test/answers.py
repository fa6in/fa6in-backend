"""
Affiche les bonnes réponses des exercices d'une skill (base de TEST), pour
pouvoir répondre juste ou faux exprès pendant les tests sur le front.

    python scripts/manual_test/answers.py 201
"""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
os.environ['DJANGO_SETTINGS_MODULE'] = 'scripts.manual_test.settings_test'

import django  # noqa: E402
django.setup()

from skills.models import Chunk, Skill  # noqa: E402

skill = Skill.objects.get(pk=int(sys.argv[1]))
print(f"{skill.code} — {skill.name}\n")
for c in skill.chunks.filter(chunk_type=Chunk.ChunkType.PRACTICE).order_by('order_index', 'id'):
    question = ' '.join((c.content or '').split())[:70]
    print(f"  [{c.id}] {question}\n        ✔ {c.correct_answer}")
