import json  # Python-словари в JSON-строки для запросов
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from threading import Barrier
from unittest import skipUnless
from unittest.mock import patch

from django.db import close_old_connections, connection
from django.test import RequestFactory, TransactionTestCase
from rest_framework.test import APITestCase

from tasks.models import Project, Projects_Group, Task
from tasks.views import _parse_due_date, _validate_task_data
from users.models import User


class ProjectLimitTest(APITestCase):
    """
    В views.py create_project есть логика:

        if projects_count >= group.limit:
            return JsonResponse({'error': 'Group project limit reached'}, status=400)

    """

    def setUp(self):
        # создаю пользователя и авторизую его

        self.user = User.objects.create_user(username="user1", password="pass")
        self.client.force_login(self.user)

        self.group = Projects_Group.objects.create(
            owner=self.user, name="SmallGroup", priority="normal", limit=2
        )

    def test_can_create_project_within_limit(self):
        """
        Проверяем: если лимит не превышен — проект создаётся успешно.
        """
        response = self.client.post(
            "/projects/create/",
            data=json.dumps(
                {
                    "name": "First Project",
                    "group_id": self.group.id,
                    "limit": 5,
                }
            ),
            content_type="application/json",
        )

        data = response.json()
        self.assertTrue(data.get("id") is not None)  # id созданного проекта
        self.assertEqual(Project.objects.filter(group=self.group).count(), 1)

    def test_cannot_exceed_group_project_limit(self):
        """
        Проверяем при превышении лимита проект НЕ создаётся и возвращается ошибка
        """
        # Заполняем группу до предела (limit=2)
        Project.objects.create(name="P1", group=self.group)
        Project.objects.create(name="P2", group=self.group)

        # пытаюсь создать 3 проект
        response = self.client.post(
            "/projects/create/",
            data=json.dumps(
                {
                    "name": "P3 — должен не создаться",
                    "group_id": self.group.id,
                    "limit": 5,
                }
            ),
            content_type="application/json",
        )

        # сервер должен вернуть 400
        self.assertEqual(response.status_code, 400)
        data = response.json()

        self.assertFalse(data["success"])
        self.assertEqual(data["code"], "PROJECT_LIMIT_REACHED")
        self.assertEqual(
            data["error"],
            "Project limit reached for this group",
        )

        # в БД должно быть ровно 2 проекта, не 3
        self.assertEqual(Project.objects.filter(group=self.group).count(), 2)

    def test_duplicate_project_returns_project_limit_error(self):
        Project.objects.create(name="P1", group=self.group)
        Project.objects.create(name="P2", group=self.group)

        response = self.client.post(
            "/projects/duplicate/",
            data=json.dumps(
                {"project_id": Project.objects.filter(group=self.group).first().id}
            ),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 400)

        data = response.json()

        self.assertFalse(data["success"])
        self.assertEqual(data["code"], "PROJECT_LIMIT_REACHED")
        self.assertEqual(
            data["error"],
            "Project limit reached for this group",
        )

        self.assertEqual(Project.objects.filter(group=self.group).count(), 2)

    def test_create_project_does_not_expose_internal_error(self):
        with patch(
            "tasks.views.Project.objects.create",
            side_effect=Exception("Sensitive database details"),
        ):
            with self.assertLogs("tasks.views", level="ERROR") as logs:
                response = self.client.post(
                    "/projects/create/",
                    data=json.dumps(
                        {
                            "name": "Test Project",
                            "group_id": self.group.id,
                            "limit": 5,
                        }
                    ),
                    content_type="application/json",
                )

        self.assertEqual(response.status_code, 500)
        self.assertEqual(
            response.json(),
            {"error": "Internal server error"},
        )
        self.assertNotIn("Sensitive database details", response.content.decode())
        self.assertIn("Sensitive database details", "\n".join(logs.output))

        def test_create_project_rejects_invalid_limits(self):
            for limit in [0, -1, 1.5, True, "abc", "1.5"]:
                with self.subTest(limit=limit):
                    response = self.client.post(
                        "/projects/create/",
                        data=json.dumps(
                            {
                                "name": "Test Project",
                                "group_id": self.group.id,
                                "limit": limit,
                            }
                        ),
                        content_type="application/json",
                    )

                    self.assertEqual(response.status_code, 400)

            self.assertEqual(Project.objects.filter(group=self.group).count(), 0)

    def test_create_project_rejects_invalid_names(self):
        for name in ["", " ", "A" * 101, 123, None, "Test\nProject"]:
            with self.subTest(name=name):
                response = self.client.post(
                    "/projects/create/",
                    data=json.dumps(
                        {
                            "name": name,
                            "group_id": self.group.id,
                            "limit": 5,
                        }
                    ),
                    content_type="application/json",
                )

                self.assertEqual(response.status_code, 400)

    def test_create_project_rejects_invalid_group_ids(self):
        for group_id in [0, -1, 1.5, True, "abc", None]:
            with self.subTest(group_id=group_id):
                response = self.client.post(
                    "/projects/create/",
                    data=json.dumps(
                        {
                            "name": "Test Project",
                            "group_id": group_id,
                            "limit": 5,
                        }
                    ),
                    content_type="application/json",
                )

                self.assertEqual(response.status_code, 400)

    def test_create_project_cannot_use_another_users_group(self):
        another_user = User.objects.create_user(
            username="another_user",
            password="pass",
        )
        foreign_group = Projects_Group.objects.create(
            owner=another_user,
            name="Foreign group",
            priority="normal",
            limit=5,
        )

        response = self.client.post(
            "/projects/create/",
            data=json.dumps(
                {
                    "name": "Test Project",
                    "group_id": foreign_group.id,
                    "limit": 5,
                }
            ),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 404)
        self.assertEqual(Project.objects.filter(group=foreign_group).count(), 0)


class TaskPermissionTest(APITestCase):
    """
    Тест на то что только владелец может управлять своей задачей,
    а чужой пользователь нет.

    """

    def setUp(self):
        # создаёю двух пользователей
        self.owner = User.objects.create_user(username="owner", password="pass")
        self.other_user = User.objects.create_user(username="other", password="pass")

        self.group = Projects_Group.objects.create(
            owner=self.owner, name="G1", limit=10
        )
        self.project = Project.objects.create(name="P1", group=self.group)
        self.task = Task.objects.create(
            title="Задача владельца",
            owner=self.owner,
            project=self.project,
        )

    def test_owner_can_delete_own_task(self):
        """
        Проверяем: владелец может удалить свою задачу.
        """
        # авторизацияя как владелец
        self.client.force_login(self.owner)

        response = self.client.post(
            "/tasks/delete/",
            data=json.dumps({"task_id": self.task.id}),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200)

        # ззадача должна исчезнуть из БД
        self.assertFalse(Task.objects.filter(id=self.task.id).exists())

    def test_owner_can_rename_own_task(self):
        """
        Проверяем: владелец может переименовать свою задачу.
        """
        self.client.force_login(self.owner)

        response = self.client.post(
            "/tasks/rename/",
            data=json.dumps({"task_id": self.task.id, "new_name": "Новое название"}),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200)

        self.task.refresh_from_db()
        self.assertEqual(self.task.title, "Новое название")

    def test_owner_can_update_task_status(self):
        """
        Проверяем можно ли изменить статус задачи на in_progress.
        """
        self.client.force_login(self.owner)

        response = self.client.post(
            "/tasks/update_status/",
            data=json.dumps({"task_id": self.task.id, "status": "in_progress"}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, "in_progress")

    def test_unauthenticated_user_cannot_delete_task(self):
        """
        Проверяем: неавторизованный пользователь не может удалять задачи.
        Мы НЕ вызываем force_login — клиент остаётся анонимным.
        """
        response = self.client.post(
            "/tasks/delete/",
            data=json.dumps({"task_id": self.task.id}),
            content_type="application/json",
        )

        self.assertNotEqual(response.status_code, 200)

        self.assertTrue(Task.objects.filter(id=self.task.id).exists())


class DuplicateProjectTest(APITestCase):
    """
    Тестирую duplicate_project из views.py

    """

    def setUp(self):
        self.user = User.objects.create_user(username="dupuser", password="pass")
        self.client.force_login(self.user)

        self.group = Projects_Group.objects.create(
            owner=self.user, name="DupGroup", limit=10
        )
        self.project = Project.objects.create(name="Original", group=self.group)

        Task.objects.create(title="Task A", owner=self.user, project=self.project)
        Task.objects.create(title="Task B", owner=self.user, project=self.project)

    def test_duplicate_project_creates_new_project(self):

        response = self.client.post(
            "/projects/duplicate/",
            data=json.dumps({"project_id": self.project.id}),
            content_type="application/json",
        )

        data = response.json()
        self.assertTrue(data.get("success"))

        self.assertEqual(Project.objects.filter(group=self.group).count(), 2)

    def test_duplicate_project_rejects_when_group_limit_reached(self):
        self.group.limit = 1
        self.group.save(update_fields=["limit"])

        response = self.client.post(
            "/projects/duplicate/",
            data=json.dumps({"project_id": self.project.id}),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.json().get("success"))
        self.assertEqual(
            Project.objects.filter(group=self.group).count(),
            1,
        )

    def test_duplicate_project_copies_all_tasks(self):
        response = self.client.post(
            "/projects/duplicate/",
            data=json.dumps({"project_id": self.project.id}),
            content_type="application/json",
        )

        data = response.json()
        new_project_id = data["project"]["id"]

        new_tasks = Task.objects.filter(project_id=new_project_id)

        self.assertEqual(new_tasks.count(), 2)

        new_titles = set(new_tasks.values_list("title", flat=True))
        self.assertIn("Task A", new_titles)
        self.assertIn("Task B", new_titles)

    def test_duplicate_project_rolls_back_on_task_creation_error(self):
        original_create = Task.objects.create
        calls = 0

        def create_task_with_error(*args, **kwargs):
            nonlocal calls
            calls += 1

            if calls == 2:
                raise Exception("Simulated task creation error")

            return original_create(*args, **kwargs)

        with patch(
            "tasks.views.Task.objects.create",
            side_effect=create_task_with_error,
        ):
            response = self.client.post(
                "/projects/duplicate/",
                data=json.dumps({"project_id": self.project.id}),
                content_type="application/json",
            )

        self.assertEqual(response.status_code, 500)
        self.assertEqual(
            response.json(),
            {
                "success": False,
                "error": "Internal server error",
            },
        )

        # Исходный проект должен остаться единственным
        self.assertEqual(Project.objects.filter(group=self.group).count(), 1)

        # Исходные задачи должны остаться, копии — отсутствовать
        self.assertEqual(Task.objects.filter(project=self.project).count(), 2)
        self.assertEqual(Task.objects.count(), 2)

    def test_duplicate_project_does_not_expose_internal_error(self):
        with patch(
            "tasks.views.Project.objects.create",
            side_effect=Exception("Sensitive database details"),
        ):
            with self.assertLogs("tasks.views", level="ERROR") as logs:
                response = self.client.post(
                    "/projects/duplicate/",
                    data=json.dumps({"project_id": self.project.id}),
                    content_type="application/json",
                )

        self.assertEqual(response.status_code, 500)
        self.assertEqual(
            response.json(),
            {
                "success": False,
                "error": "Internal server error",
            },
        )
        self.assertNotIn("Sensitive database details", response.content.decode())
        self.assertIn("Sensitive database details", "\n".join(logs.output))

    def test_duplicate_respects_group_limit(self):

        for i in range(9):
            Project.objects.create(name=f"Filler {i}", group=self.group)

        response = self.client.post(
            "/projects/duplicate/",
            data=json.dumps({"project_id": self.project.id}),
            content_type="application/json",
        )

        data = response.json()
        self.assertEqual(response.status_code, 400)

        self.assertFalse(data.get("success"))

    def test_duplicate_project_rejects_get(self):
        response = self.client.get("/projects/duplicate/")

        self.assertEqual(response.status_code, 405)
        self.assertEqual(
            response.json(),
            {"success": False, "error": "Method not allowed"},
        )

    def test_duplicate_project_returns_404_for_missing_project(self):
        response = self.client.post(
            "/projects/duplicate/",
            data=json.dumps({"project_id": 999999}),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 404)
        self.assertEqual(
            response.json(),
            {"success": False, "error": "Project not found"},
        )


class CreateTaskTest(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="taskuser", password="pass")
        self.client.force_login(self.user)
        self.group = Projects_Group.objects.create(owner=self.user, name="G", limit=10)
        self.project = Project.objects.create(name="P", group=self.group)

    def test_create_task_successfully(self):

        response = self.client.post(
            "/tasks/create/",
            data=json.dumps(
                {
                    "title": "Новая задача",
                    "description": "Описание",
                    "status": "todo",
                    "priority": "high",
                    "project_id": self.project.id,
                }
            ),
            content_type="application/json",
        )

        data = response.json()
        self.assertTrue(data.get("success"))

        self.assertTrue(Task.objects.filter(title="Новая задача").exists())

    def test_created_task_belongs_to_correct_user(self):

        self.client.post(
            "/tasks/create/",
            data=json.dumps(
                {
                    "title": "Моя задача",
                    "project_id": self.project.id,
                }
            ),
            content_type="application/json",
        )

        task = Task.objects.get(title="Моя задача")

        self.assertEqual(task.owner, self.user)

    def test_create_task_requires_login(self):

        self.client.logout()

        response = self.client.post(
            "/tasks/create/",
            data=json.dumps(
                {
                    "title": "Задача без логина",
                    "project_id": self.project.id,
                }
            ),
            content_type="application/json",
        )

        self.assertNotEqual(response.status_code, 200)
        self.assertFalse(Task.objects.filter(title="Задача без логина").exists())

    def test_create_task_rejects_empty_title(self):
        response = self.client.post(
            "/tasks/create/",
            data=json.dumps(
                {
                    "title": "   ",
                    "project_id": self.project.id,
                }
            ),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(Task.objects.count(), 0)

    def test_create_task_rejects_overlong_title(self):
        response = self.client.post(
            "/tasks/create/",
            data=json.dumps(
                {
                    "title": "a" * 101,
                    "project_id": self.project.id,
                }
            ),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(Task.objects.count(), 0)

    def test_create_task_rejects_missing_title(self):
        response = self.client.post(
            "/tasks/create/",
            data=json.dumps(
                {
                    "project_id": self.project.id,
                }
            ),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(Task.objects.count(), 0)

    def test_create_task_rejects_invalid_status(self):
        response = self.client.post(
            "/tasks/create/",
            data=json.dumps(
                {
                    "title": "Valid title",
                    "status": "unknown",
                    "project_id": self.project.id,
                }
            ),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(Task.objects.count(), 0)

    def test_create_task_rejects_invalid_priority(self):
        response = self.client.post(
            "/tasks/create/",
            data=json.dumps(
                {
                    "title": "Valid title",
                    "priority": "urgent",
                    "project_id": self.project.id,
                }
            ),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(Task.objects.count(), 0)

    def test_create_task_rejects_invalid_json(self):
        response = self.client.post(
            "/tasks/create/",
            data="{invalid json",
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(Task.objects.count(), 0)

    def test_create_task_rejects_json_array(self):
        response = self.client.post(
            "/tasks/create/",
            data=json.dumps(["not", "an", "object"]),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(Task.objects.count(), 0)

    def test_task_mutation_endpoints_reject_get(self):
        endpoints = [
            "/tasks/create/",
            "/tasks/rename/",
            "/tasks/delete/",
            "/tasks/duplicate/",
            "/tasks/update_status/",
            "/tasks/update_description/",
            "/tasks/update_due_date/",
            "/tasks/update_assignee/",
            "/tasks/move/",
            "/tasks/update_priority/",
            "/tasks/reorder/",
        ]

        initial_task_count = Task.objects.count()

        for url in endpoints:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 405)

        self.assertEqual(Task.objects.count(), initial_task_count)


class TaskValidationHelpersTest(APITestCase):
    def test_parse_due_date_with_none(self):
        self.assertIsNone(_parse_due_date(None))

    def test_parse_due_date_with_empty_string(self):
        self.assertIsNone(_parse_due_date(""))

    def test_parse_due_date_with_valid_date(self):
        result = _parse_due_date("2026-12-31")
        self.assertEqual(
            result,
            datetime(2026, 12, 31, 0, 0),
        )

    def test_parse_due_date_with_non_string(self):
        with self.assertRaises(ValueError):
            _parse_due_date(123)

    def test_parse_due_date_with_invalid_format(self):
        with self.assertRaises(ValueError):
            _parse_due_date("31-12-2026")

    def test_validate_task_data_without_required_title(self):
        self.assertIsNone(_validate_task_data({}, require_title=False))

    def test_validate_task_data_with_non_string_description(self):
        result = _validate_task_data(
            {
                "title": "Valid title",
                "description": 123,
            }
        )
        self.assertEqual(result, "Description must be a string")

    def test_validate_task_data_with_valid_data(self):
        result = _validate_task_data(
            {
                "title": "Valid title",
                "status": "todo",
                "priority": "low",
                "description": "Description",
            }
        )
        self.assertIsNone(result)


class CreateGroupTest(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="group_test_user",
            password="testpass123",
        )
        self.client.force_login(self.user)
        self.url = "/groups/create/"

    def create_group(self, data):
        return self.client.post(
            self.url,
            data=json.dumps(data),
            content_type="application/json",
        )

    def test_create_group_success(self):
        response = self.create_group(
            {
                "name": "Work",
                "priority": "high",
                "limit": 5,
            }
        )

        data = response.json()
        self.assertEqual(data["name"], "Work")
        self.assertEqual(data["priority"], "high")
        self.assertEqual(data["limit"], 5)

    def test_create_group_with_empty_name(self):
        response = self.create_group(
            {
                "name": " ",
                "priority": "normal",
                "limit": 5,
            }
        )

        self.assertEqual(response.status_code, 400)

    def test_create_group_with_invalid_json(self):
        response = self.client.post(
            self.url,
            data="{invalid json",
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 400)

    def test_create_group_with_invalid_priority(self):
        response = self.create_group(
            {
                "name": "Work",
                "priority": "urgent",
                "limit": 5,
            }
        )

        self.assertEqual(response.status_code, 400)

    def test_create_group_with_invalid_limit(self):
        response = self.create_group(
            {
                "name": "Work",
                "priority": "normal",
                "limit": 0,
            }
        )

        self.assertEqual(response.status_code, 400)

    def test_create_group_with_duplicate_name(self):
        self.create_group(
            {
                "name": "Work",
                "priority": "normal",
                "limit": 5,
            }
        )

        response = self.create_group(
            {
                "name": "Work",
                "priority": "high",
                "limit": 3,
            }
        )

        self.assertEqual(response.status_code, 400)

    def test_create_group_with_name_over_100_characters(self):
        response = self.create_group(
            {
                "name": "A" * 101,
                "priority": "normal",
                "limit": 5,
            }
        )

        self.assertEqual(response.status_code, 400)

    def test_create_group_rejects_invalid_limits(self):
        for limit in [0, -1, 1.5, True, "abc", "1.5"]:
            with self.subTest(limit=limit):
                response = self.create_group(
                    {
                        "name": "Work",
                        "priority": "normal",
                        "limit": limit,
                    }
                )

                self.assertEqual(response.status_code, 400)

    def test_create_group_rejects_invalid_names(self):
        for name in [123, None, "A" * 101, "Work\nGroup"]:
            with self.subTest(name=name):
                response = self.create_group(
                    {
                        "name": name,
                        "priority": "normal",
                        "limit": 5,
                    }
                )

                self.assertEqual(response.status_code, 400)

    def test_create_group_rejects_invalid_request_body(self):
        response = self.client.post(
            self.url,
            data=json.dumps(["Work", "normal", 5]),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 400)


@skipUnless(
    connection.vendor == "postgresql",
    "Concurrency tests require PostgreSQL",
)
class ProjectConcurrencyTest(TransactionTestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="concurrent_user",
            password="pass",
        )
        self.group = Projects_Group.objects.create(
            owner=self.user,
            name="ConcurrentGroup",
            priority="normal",
            limit=1,
        )
        self.barrier = Barrier(2)

    def _send_request(self, path, payload, user_id):
        close_old_connections()

        try:
            self.barrier.wait(timeout=10)

            request = RequestFactory().post(
                path,
                data=json.dumps(payload),
                content_type="application/json",
            )
            request.user = User.objects.get(pk=user_id)

            if path == "/projects/create/":
                from tasks.views import create_project

                response = create_project(request)
            else:
                from tasks.views import duplicate_project

                response = duplicate_project(request)

            return response.status_code
        finally:
            close_old_connections()

    def _run_concurrent_requests(self, path, payload):
        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [
                executor.submit(
                    self._send_request,
                    path,
                    payload,
                    self.user.pk,
                )
                for _ in range(2)
            ]
            return [future.result(timeout=20) for future in futures]

    def test_concurrent_create_project_respects_group_limit(self):
        statuses = self._run_concurrent_requests(
            "/projects/create/",
            {
                "name": "Concurrent project",
                "group_id": self.group.pk,
                "limit": 5,
            },
        )

        self.assertCountEqual(statuses, [200, 400])
        self.assertEqual(
            Project.objects.filter(group=self.group).count(),
            1,
        )

    def test_concurrent_duplicate_project_respects_group_limit(self):
        source_project = Project.objects.create(
            name="Source project",
            group=self.group,
        )
        self.group.limit = 2
        self.group.save(update_fields=["limit"])

        statuses = self._run_concurrent_requests(
            "/projects/duplicate/",
            {"project_id": source_project.pk},
        )

        self.assertCountEqual(statuses, [200, 400])
        self.assertEqual(
            Project.objects.filter(group=self.group).count(),
            2,
        )
