"""Tests for config validation."""

import pytest

from app.core.config import Settings


class TestCorsValidation:
    def test_wildcard_cors_in_prod_raises(self, monkeypatch):
        monkeypatch.setenv("CORS_ORIGINS", "*")
        monkeypatch.setenv("ENVIRONMENT", "prod")
        with pytest.raises(ValueError, match=r"CORS_ORIGINS=\*"):
            Settings()

    def test_wildcard_cors_in_local_is_allowed(self, monkeypatch):
        monkeypatch.setenv("CORS_ORIGINS", "*")
        monkeypatch.setenv("ENVIRONMENT", "local")
        # Should not raise
        Settings()

    def test_wildcard_cors_in_development_is_allowed(self, monkeypatch):
        monkeypatch.setenv("CORS_ORIGINS", "*")
        monkeypatch.setenv("ENVIRONMENT", "development")
        # Should not raise -- "development" is the default ENVIRONMENT value.
        Settings()

    def test_explicit_origins_in_prod_is_allowed(self, monkeypatch):
        monkeypatch.setenv("CORS_ORIGINS", "https://brc-analytics.org")
        monkeypatch.setenv("ENVIRONMENT", "prod")
        monkeypatch.setenv("SESSION_COOKIE_SECRET", "x")
        s = Settings()
        assert "*" not in s.CORS_ORIGINS

    def test_wildcard_in_one_of_many_origins_in_prod_raises(self, monkeypatch):
        monkeypatch.setenv("CORS_ORIGINS", "https://brc-analytics.org,*")
        monkeypatch.setenv("ENVIRONMENT", "prod")
        with pytest.raises(ValueError, match=r"CORS_ORIGINS=\*"):
            Settings()


class TestCorsOriginNormalization:
    def test_strips_whitespace_around_entries(self, monkeypatch):
        monkeypatch.setenv(
            "CORS_ORIGINS", "https://a.com, https://b.com ,  https://c.com"
        )
        monkeypatch.setenv("ENVIRONMENT", "development")
        s = Settings()
        assert s.CORS_ORIGINS == [
            "https://a.com",
            "https://b.com",
            "https://c.com",
        ]

    def test_drops_empty_entries(self, monkeypatch):
        monkeypatch.setenv("CORS_ORIGINS", "https://a.com,,  ,https://b.com")
        monkeypatch.setenv("ENVIRONMENT", "development")
        s = Settings()
        assert s.CORS_ORIGINS == ["https://a.com", "https://b.com"]


class TestSessionCookieSecretValidation:
    def test_empty_secret_in_prod_raises(self, monkeypatch):
        monkeypatch.setenv("ENVIRONMENT", "prod")
        monkeypatch.delenv("SESSION_COOKIE_SECRET", raising=False)
        with pytest.raises(ValueError, match=r"SESSION_COOKIE_SECRET"):
            Settings()

    def test_empty_secret_in_local_is_allowed(self, monkeypatch):
        monkeypatch.setenv("ENVIRONMENT", "local")
        monkeypatch.delenv("SESSION_COOKIE_SECRET", raising=False)
        # Should not raise -- dev gets an ephemeral secret instead.
        Settings()

    def test_empty_secret_in_dev_generates_ephemeral_one(self, monkeypatch):
        monkeypatch.setenv("ENVIRONMENT", "development")
        monkeypatch.delenv("SESSION_COOKIE_SECRET", raising=False)
        s = Settings()
        # Never empty, so session binding can't be switched off by omission.
        assert len(s.SESSION_COOKIE_SECRET) >= 32
        assert s.SESSION_COOKIE_SECRET_EPHEMERAL is True
        assert Settings().SESSION_COOKIE_SECRET != s.SESSION_COOKIE_SECRET

    def test_configured_secret_is_not_ephemeral(self, monkeypatch):
        monkeypatch.setenv("SESSION_COOKIE_SECRET", "some-secret")
        assert Settings().SESSION_COOKIE_SECRET_EPHEMERAL is False

    def test_empty_secret_in_development_is_allowed(self, monkeypatch):
        monkeypatch.setenv("ENVIRONMENT", "development")
        monkeypatch.delenv("SESSION_COOKIE_SECRET", raising=False)
        # Should not raise -- "development" is the default ENVIRONMENT value.
        Settings()

    def test_secret_set_in_prod_is_allowed(self, monkeypatch):
        monkeypatch.setenv("ENVIRONMENT", "prod")
        monkeypatch.setenv("SESSION_COOKIE_SECRET", "some-secret")
        s = Settings()
        assert s.SESSION_COOKIE_SECRET == "some-secret"


class TestNotifySettingsValidation:
    """A bad sender or link would fail every email quietly, so refuse to start."""

    @pytest.mark.parametrize(
        "sender",
        ["noreply@galaxyproject.org", "Logan Search <noreply@galaxyproject.org>"],
    )
    def test_good_sender_is_allowed(self, monkeypatch, sender):
        monkeypatch.setenv("NOTIFY_FROM", sender)
        assert Settings().NOTIFY_FROM == sender

    @pytest.mark.parametrize(
        "sender",
        ["noreply", "Logan Search noreply@galaxyproject.org", "Logan <noreply>"],
    )
    def test_bad_sender_raises(self, monkeypatch, sender):
        monkeypatch.setenv("NOTIFY_FROM", sender)
        with pytest.raises(ValueError, match=r"NOTIFY_FROM"):
            Settings()

    def test_good_result_urls_are_allowed(self, monkeypatch):
        urls = "https://a.org/logan-search?job=,https://b.org/search?q=1&job="
        monkeypatch.setenv("NOTIFY_RESULT_URLS", urls)
        assert Settings().NOTIFY_RESULT_URLS == urls.split(",")

    @pytest.mark.parametrize(
        "url",
        [
            "https://a.org/logan-search",
            "https://a.org/logan-search?job",
            "a.org/logan-search?job=",
            "javascript:alert(1)//?job=",
            # One bad part each, so dropping either check fails a case.
            "ftp://a.org/r?job=",
            "https:///r?job=",
        ],
    )
    def test_bad_result_url_raises(self, monkeypatch, url):
        monkeypatch.setenv("NOTIFY_RESULT_URLS", f"https://ok.org/r?job=,{url}")
        with pytest.raises(ValueError, match=r"NOTIFY_RESULT_URLS"):
            Settings()

    def test_unset_is_allowed(self, monkeypatch):
        monkeypatch.delenv("NOTIFY_FROM", raising=False)
        monkeypatch.delenv("NOTIFY_RESULT_URLS", raising=False)
        Settings()
