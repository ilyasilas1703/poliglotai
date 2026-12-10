from django.db import migrations, models


def fill_levels(apps, schema_editor):
    from vocabulary.wiktionary import RANK_OFFSET, cefr_for_rank, cefr_for_step

    Vocabulary = apps.get_model("vocabulary", "Vocabulary")
    for word in Vocabulary.objects.select_related("course_step").only("frequency_rank", "source", "course_step"):
        if word.course_step_id:
            word.cefr_level = cefr_for_step(word.course_step.number)
        elif word.source == "wiktionary":
            word.cefr_level = cefr_for_rank(max(1, word.frequency_rank - RANK_OFFSET))
        else:
            continue
        word.save(update_fields=["cefr_level"])


class Migration(migrations.Migration):
    dependencies = [("vocabulary", "0009_guided_lessons")]

    operations = [
        migrations.AddField(
            model_name="vocabulary",
            name="cefr_level",
            field=models.CharField(
                blank=True,
                choices=[("A1", "A1"), ("A2", "A2"), ("B1", "B1"), ("B2", "B2"), ("C1", "C1")],
                db_index=True,
                help_text="Course words: from their step. Dictionary words: estimated from frequency; the "
                "methodologist may correct it.",
                max_length=2,
                verbose_name="CEFR level",
            ),
        ),
        migrations.RunPython(fill_levels, migrations.RunPython.noop),
    ]
