"""The guards in conftest.py. If one of these fails, trust no other test run."""

import os
import socket
from pathlib import Path

import openai
import pytest
from conftest import SECRET_VARS, RealWorldAccess
from dotenv import load_dotenv


def test_no_credentials_in_the_environment():
    assert [name for name in SECRET_VARS if os.environ.get(name)] == []


def test_env_files_are_not_loaded_and_cannot_be_opened(tmp_path):
    assert not load_dotenv(tmp_path / ".env")
    with pytest.raises(RealWorldAccess):
        open(tmp_path / ".env")
    with pytest.raises(RealWorldAccess):
        (tmp_path / ".env").read_text()


def test_clients_refuse_keys_that_are_not_made_up():
    with pytest.raises(RealWorldAccess):
        openai.OpenAI(api_key="could-be-real")


def test_other_machines_cannot_be_reached():
    with pytest.raises(RealWorldAccess):
        openai.OpenAI(api_key="test", max_retries=0).models.list()
    with pytest.raises(RealWorldAccess):
        socket.create_connection(("192.0.2.1", 443), timeout=1)


def test_programs_only_read_env_from_the_current_folder():
    root = Path(__file__).parent.parent
    programs = [*root.glob("*.py"), *root.glob("scripts/*.py"), *root.glob("control_panel/*.py"), *root.glob("src/**/*.py")]
    for program in programs:
        assert "load_dotenv()" not in program.read_text(encoding="utf-8"), program.name
