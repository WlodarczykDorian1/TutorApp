from dataclasses import dataclass

from courses.choices import YEAR_CHOICES, MonthChoices, SubjectChoices
from examination_tasks.choices import ExamTypeChoices, FormulaChoices, LevelTypeChoices


@dataclass(frozen=True, kw_only=True)
class ExamMetadata:
    exam_type: ExamTypeChoices | None = None
    subject: SubjectChoices | None = None
    year: YEAR_CHOICES | None = None
    month: MonthChoices | None = None
    level_type: LevelTypeChoices | None = None
    formula: FormulaChoices | None = None
