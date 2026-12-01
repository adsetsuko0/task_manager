from django.apps import apps
from django.contrib.auth import get_user_model
from django.db.models.signals import post_save
from django.test import TestCase
from rest_framework.test import APITestCase

from tasks.models import UserProfile
from users.models import User


class RegistrationTest(APITestCase):
    def test_successful_registration_creates_user(self):
        response = self.client.post(
            "/register/",
            {
                "username": "newuser",
                "password": "strongpass123",
                "password2": "strongpass123",
            },
        )

        self.assertEqual(response.status_code, 302)

        self.assertTrue(User.objects.filter(username="newuser").exists())

    def test_registration_rejects_weak_passwords(self):
        weak_passwords = [
            ("shortuser", "abc"),
            ("commonuser", "password"),
            ("numericuser", "12345678"),
            ("similaruser", "similaruser123"),
        ]

        for username, password in weak_passwords:
            with self.subTest(password=password):
                response = self.client.post(
                    "/register/",
                    {
                        "username": username,
                        "password": password,
                        "password2": password,
                    },
                )

                self.assertEqual(response.status_code, 200)
                self.assertFalse(User.objects.filter(username=username).exists())

    def test_registration_fails_if_passwords_dont_match(self):
        response = self.client.post(
            "/register/",
            {
                "username": "user2",
                "password": "pass1234",
                "password2": "DIFFERENT",  # намеренно другой пароль
            },
        )

        self.assertEqual(response.status_code, 200)

        self.assertFalse(User.objects.filter(username="user2").exists())

    def test_registration_fails_if_username_already_taken(self):
        User.objects.create_user(username="existinguser", password="pass")

        self.client.post(
            "/register/",
            {
                "username": "existinguser",
                "password": "newpass123",
                "password2": "newpass123",
            },
        )

        self.assertEqual(User.objects.filter(username="existinguser").count(), 1)


class LoginTest(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="testuser",
            password="correctpass",
        )

    def test_login_with_correct_credentials_redirects(self):
        response = self.client.post(
            "/login/",
            {
                "username": "testuser",
                "password": "correctpass",
            },
        )
        self.assertEqual(response.status_code, 302)

    def test_login_with_wrong_password_shows_error(self):
        response = self.client.post(
            "/login/",
            {
                "username": "testuser",
                "password": "wrongpassword",
            },
        )
        self.assertEqual(response.status_code, 200)

    def test_login_with_nonexistent_user_shows_error(self):

        response = self.client.post(
            "/login/",
            {
                "username": "nobody",
                "password": "pass",
            },
        )
        self.assertEqual(response.status_code, 200)


class UserProfileSignalRegistrationTest(TestCase):
    def test_signal_registered_without_importing_views(self):
        tasks_config = apps.get_app_config("tasks")

        self.assertEqual(tasks_config.__class__.__name__, "TasksConfig")
        self.assertTrue(post_save.has_listeners(get_user_model()))


class UserProfileSignalTest(APITestCase):
    def test_user_profile_created_automatically(self):

        # создаём пользователя — сигнал должен сработать автоматически
        user = User.objects.create_user(username="signaluser", password="pass")

        # проверяем что UserProfile появился в БД для этого пользователя
        self.assertTrue(UserProfile.objects.filter(user=user).exists())

    def test_profile_linked_to_correct_user(self):

        user = User.objects.create_user(username="profileuser", password="pass")
        profile = UserProfile.objects.get(user=user)

        # profile.user должен быть нашим пользователем
        self.assertEqual(profile.user, user)


class ApiAuthTest(TestCase):
    def test_register_cannot_set_admin_role(self):
        response = self.client.post(
            "/api/auth/register/",
            {"username": "newuser", "password": "StrongPass123", "role": "admin"},
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(User.objects.get(username="newuser").role, "user")

    def test_login_returns_tokens(self):
        User.objects.create_user(username="u1", password="StrongPass123")
        response = self.client.post(
            "/api/auth/login/", {"username": "u1", "password": "StrongPass123"}
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("access", response.json())

    def test_me_requires_token(self):
        self.assertEqual(self.client.get("/api/users/me/").status_code, 401)

    def test_register_does_not_return_password(self):
        response = self.client.post(
            "/api/auth/register/",
            {"username": "safeuser", "password": "StrongPass123"},
        )

        self.assertEqual(response.status_code, 201)
        self.assertNotIn("password", response.json())

    def test_register_rejects_weak_password(self):
        response = self.client.post(
            "/api/auth/register/",
            {"username": "weakuser", "password": "abc"},
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(User.objects.filter(username="weakuser").exists())

    def test_me_returns_authenticated_user(self):
        user = User.objects.create_user(
            username="profileuser",
            password="StrongPass123",
        )
        response = self.client.post(
            "/api/auth/login/",
            {"username": "profileuser", "password": "StrongPass123"},
        )
        self.assertEqual(response.status_code, 200)

        self.client.defaults["HTTP_AUTHORIZATION"] = (
            f"Bearer {response.json()['access']}"
        )
        profile_response = self.client.get("/api/users/me/")

        self.assertEqual(profile_response.status_code, 200)
        self.assertEqual(profile_response.json()["username"], user.username)
