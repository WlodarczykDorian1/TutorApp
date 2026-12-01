"""Tests for examination_tasks.signals."""

from django.core.files.base import ContentFile
from django.db import IntegrityError, models
from django.test import TestCase, TransactionTestCase, override_settings
from examination_tasks.choices import LevelTypeChoices
from examination_tasks.tests.factories import (
    ExamFactory,
    ExamSubtaskFactory,
    ExamTaskFactory,
)
from factory.django import DjangoModelFactory

IN_MEMORY_STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
    "staticfiles": {
        "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage",
    },
}

EXAM_FILE_FIELDS = ("tasks_file", "solutions_file")
EXAM_TASK_FILE_FIELDS = ("intro_screen",)
EXAM_SUBTASK_FILE_FIELDS = ("instruction_screen", "solution_screen")


class FileStorageAssertionMixin:
    """Provide assertions for checking files in the storage."""

    def get_file_names(
        self,
        instance: models.Model,
        field_names: tuple[str, ...],
    ) -> dict[str, str]:
        """Collect names of the files stored in the given file fields.

        Args:
            instance: Model instance to read the file fields from.
            field_names: Names of the file fields to collect.

        Returns:
            Mapping of each file field name to the name of its file in the storage.
        """
        return {
            field_name: getattr(instance, field_name).name for field_name in field_names
        }

    def assert_files_exist(
        self,
        instance: models.Model,
        file_names: dict[str, str],
        should_exist: bool,
        stage: str,
    ) -> None:
        """Assert whether the given files exist in the storage.

        Each file is checked in a separate subtest, so a failure
        shows which field and stage it concerns.

        Args:
            instance: Model instance to read the file storages from.
            file_names: Mapping of each file field name to the name of its file.
            should_exist: True if the files are expected to exist, False otherwise.
            stage: Label of the test stage shown in the subtest report.
        """
        for field_name, file_name in file_names.items():
            with self.subTest(field_name=field_name, stage=stage):
                storage = getattr(instance, field_name).storage
                self.assertEqual(storage.exists(file_name), should_exist)


class FileSignalTestsMixin(FileStorageAssertionMixin):
    """Provide signal tests shared by models with file fields."""

    factory: type[DjangoModelFactory]
    FILE_FIELDS: tuple[str, ...]

    def create_instance(self) -> models.Model:
        """Create an instance of the model and return it.

        Subclasses can override this method if they need to pass
        custom factory arguments, such as traits.

        Returns:
            Instance saved in the database with filled file fields.
        """
        return self.factory()

    def change_non_file_field(self, instance: models.Model) -> None:
        """Change a model field that is not a file field.

        Subclasses must override this method so the keep-files test
        saves the instance with a real change that is not a file.

        Args:
            instance: Model instance to modify before saving.
        """
        raise NotImplementedError(
            "Subclasses must override change_non_file_field() "
            "to modify a non-file field."
        )

    def test_files_are_removed_after_delete(self) -> None:
        """Deleting an instance removes its files from the storage."""
        instance = self.create_instance()
        file_names = self.get_file_names(instance, self.FILE_FIELDS)

        self.assert_files_exist(
            instance, file_names, should_exist=True, stage="before delete"
        )

        with self.captureOnCommitCallbacks(execute=True):
            instance.delete()

        self.assert_files_exist(
            instance, file_names, should_exist=False, stage="after delete"
        )

    def test_files_are_removed_after_queryset_delete(self) -> None:
        """Deleting instances through a queryset removes their files from the storage."""
        instance = self.create_instance()
        file_names = self.get_file_names(instance, self.FILE_FIELDS)

        self.assert_files_exist(
            instance, file_names, should_exist=True, stage="before queryset delete"
        )

        with self.captureOnCommitCallbacks(execute=True):
            type(instance)._default_manager.filter(pk=instance.pk).delete()

        self.assert_files_exist(
            instance, file_names, should_exist=False, stage="after queryset delete"
        )

    def test_old_file_is_removed_after_replace(self) -> None:
        """Replacing a file removes the old one and keeps the other files intact."""
        for replaced_field in self.FILE_FIELDS:
            with self.subTest(replaced_field=replaced_field):
                instance = self.create_instance()
                file_names = self.get_file_names(instance, self.FILE_FIELDS)

                self.assert_files_exist(
                    instance, file_names, should_exist=True, stage="before replace"
                )

                new_file = ContentFile(b"new content", name=f"new_{replaced_field}.pdf")

                with self.captureOnCommitCallbacks(execute=True):
                    setattr(instance, replaced_field, new_file)
                    instance.save()

                storage = getattr(instance, replaced_field).storage

                old_name = file_names[replaced_field]
                self.assertFalse(storage.exists(old_name))

                new_name = getattr(instance, replaced_field).name
                self.assertTrue(storage.exists(new_name))

                untouched_file_names = {
                    field_name: file_name
                    for field_name, file_name in file_names.items()
                    if field_name != replaced_field
                }

                self.assert_files_exist(
                    instance,
                    untouched_file_names,
                    should_exist=True,
                    stage="after replace",
                )

    def test_files_are_kept_when_other_field_changes(self) -> None:
        """Changing another field keeps files in the storage."""
        instance = self.create_instance()
        file_names = self.get_file_names(instance, self.FILE_FIELDS)

        self.assert_files_exist(
            instance, file_names, should_exist=True, stage="before save"
        )

        with self.captureOnCommitCallbacks(execute=True) as callbacks:
            self.change_non_file_field(instance)
            instance.save()

        self.assertEqual(len(callbacks), 0)

        self.assert_files_exist(
            instance, file_names, should_exist=True, stage="after save"
        )


class OptionalFileSignalTestMixin:
    """Provide signal tests for models whose file fields are optional."""

    def test_instance_without_files_is_deleted_without_errors(self) -> None:
        """Deleting an instance without files schedules no file deletions."""
        instance = self.factory()

        for field_name in self.FILE_FIELDS:
            with self.subTest(field_name=field_name, stage="before delete"):
                self.assertFalse(getattr(instance, field_name).name)

        with self.captureOnCommitCallbacks(execute=True) as callbacks:
            instance.delete()

        self.assertEqual(len(callbacks), 0)


@override_settings(STORAGES=IN_MEMORY_STORAGES)
class ExamFileSignalTests(FileSignalTestsMixin, TestCase):
    """Tests for cleaning up exam files in the storage."""

    factory = ExamFactory
    FILE_FIELDS = EXAM_FILE_FIELDS

    def change_non_file_field(self, instance: models.Model) -> None:
        """Change the exam level type."""
        instance.level_type = LevelTypeChoices.EXTENDED


@override_settings(STORAGES=IN_MEMORY_STORAGES)
class ExamTaskFileSignalTests(
    FileSignalTestsMixin, OptionalFileSignalTestMixin, TestCase
):
    """Tests for cleaning up exam task files in the storage."""

    factory = ExamTaskFactory
    FILE_FIELDS = EXAM_TASK_FILE_FIELDS

    def create_instance(self) -> models.Model:
        """Create an exam task with an intro screen."""
        return self.factory(with_intro=True)

    def change_non_file_field(self, instance: models.Model) -> None:
        """Change the exam task intro content."""
        instance.intro_content = "This is an intro."


@override_settings(STORAGES=IN_MEMORY_STORAGES)
class ExamSubtaskFileSignalTests(
    FileSignalTestsMixin, OptionalFileSignalTestMixin, TestCase
):
    """Tests for cleaning up exam subtask files in the storage."""

    factory = ExamSubtaskFactory
    FILE_FIELDS = EXAM_SUBTASK_FILE_FIELDS

    def create_instance(self) -> models.Model:
        """Create an exam subtask with all screens."""
        return self.factory(with_all_screens=True)

    def change_non_file_field(self, instance: models.Model) -> None:
        """Change the exam subtask instruction content."""
        instance.instruction_content = "This is an instruction."


@override_settings(STORAGES=IN_MEMORY_STORAGES)
class ExamCascadeFileSignalTests(FileStorageAssertionMixin, TestCase):
    """Tests for removing files of exam tasks and subtasks deleted by cascade."""

    def test_files_are_deleted_by_cascade(self) -> None:
        """Deleting an exam removes files of its tasks and subtasks."""
        exam = ExamFactory()
        exam_task = ExamTaskFactory(exam=exam, with_intro=True)
        exam_subtask = ExamSubtaskFactory(exam_task=exam_task, with_all_screens=True)

        self.assertEqual(exam_task.exam, exam)
        self.assertEqual(exam_subtask.exam_task.exam, exam)

        exam_task_file_names = self.get_file_names(exam_task, EXAM_TASK_FILE_FIELDS)
        exam_subtask_file_names = self.get_file_names(
            exam_subtask, EXAM_SUBTASK_FILE_FIELDS
        )

        self.assert_files_exist(
            exam_task, exam_task_file_names, should_exist=True, stage="before delete"
        )
        self.assert_files_exist(
            exam_subtask,
            exam_subtask_file_names,
            should_exist=True,
            stage="before delete",
        )

        with self.captureOnCommitCallbacks(execute=True):
            exam.delete()

        self.assert_files_exist(
            exam_task, exam_task_file_names, should_exist=False, stage="after delete"
        )
        self.assert_files_exist(
            exam_subtask,
            exam_subtask_file_names,
            should_exist=False,
            stage="after delete",
        )


@override_settings(STORAGES=IN_MEMORY_STORAGES)
class ExamFailedSaveFileSignalTests(FileStorageAssertionMixin, TransactionTestCase):
    """Tests for keeping exam files when saving to the database fails."""

    def test_old_file_is_kept_when_save_fails(self) -> None:
        """A failed save after replacing a file keeps the old file in the storage."""
        exam = ExamFactory()
        file_names = self.get_file_names(exam, EXAM_FILE_FIELDS)

        self.assert_files_exist(
            exam, file_names, should_exist=True, stage="before save"
        )

        exam.tasks_file = ContentFile(b"new content", name="new_tasks.pdf")
        exam.year = None

        with self.assertRaises(IntegrityError):
            exam.save()

        self.assert_files_exist(
            exam, file_names, should_exist=True, stage="after failed save"
        )


@override_settings(STORAGES=IN_MEMORY_STORAGES)
class ExamRawSaveFileSignalTests(FileStorageAssertionMixin, TestCase):
    """Tests for keeping exam files when the exam is saved in raw mode."""

    def test_files_are_kept_after_raw_save(self) -> None:
        """Saving an exam in raw mode schedules no file deletions."""
        exam = ExamFactory()
        file_names = self.get_file_names(exam, EXAM_FILE_FIELDS)

        self.assert_files_exist(
            exam, file_names, should_exist=True, stage="before raw save"
        )

        exam.tasks_file = "exams/other_tasks.pdf"

        with self.captureOnCommitCallbacks(execute=True) as callbacks:
            exam.save_base(raw=True)

        self.assertEqual(len(callbacks), 0)

        self.assert_files_exist(
            exam, file_names, should_exist=True, stage="after raw save"
        )
