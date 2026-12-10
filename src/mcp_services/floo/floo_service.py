"""
Floo MCP Service Implementation for MCPMark
===========================================

Floo is a remote MCP server (Streamable HTTP) that lets an agent build and
run production web apps: hosting, Postgres, auth, scheduled jobs and
storage, managed through MCP. Unlike the stdio services, there is no local
server process to spawn and no per-task backend to seed: tasks run against
the Floo account behind the configured API key, so use a dedicated
evaluation account/org for benchmarking.

The three service components (task manager, state manager, login helper)
live in this single module; they are registered in ``src/services.py``
under the ``floo`` service name, modeled on the InsForge service, with the
remote-HTTP wiring modeled on the Supabase/GitHub HTTP services.

Configuration (via ``.mcp_env``):
    FLOO_KEY      Floo API key, sent as ``Authorization: Bearer <key>``
    FLOO_MCP_URL  Optional override, defaults to https://api.getfloo.com/mcp

Docs: https://getfloo.com/docs/guides/mcp
"""

import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests

from src.base.login_helper import BaseLoginHelper
from src.base.state_manager import BaseStateManager, InitialStateInfo
from src.base.task_manager import BaseTask, BaseTaskManager
from src.logger import get_logger

logger = get_logger(__name__)

DEFAULT_MCP_URL = "https://api.getfloo.com/mcp"


@dataclass
class FlooTask(BaseTask):
    """Floo-specific task with connection information."""

    task_name: str = ""
    mcp_url: Optional[str] = None
    api_key: Optional[str] = None


class FlooTaskManager(BaseTaskManager):
    """Manages Floo tasks for MCPMark evaluation.

    Tasks are discovered from ``tasks/floo/<task_suite>/<category>/<task>/``
    with the usual ``meta.json`` / ``description.md`` / ``verify.py`` layout.
    """

    def __init__(self, tasks_root: Path = None, task_suite: str = "standard"):
        if tasks_root is None:
            tasks_root = Path(__file__).resolve().parents[3] / "tasks"

        super().__init__(
            tasks_root,
            mcp_service="floo",
            task_class=FlooTask,
            task_organization="file",
            task_suite=task_suite,
        )

    def _create_task_from_files(
        self, category_id: str, task_files_info: Dict[str, Any]
    ) -> Optional[FlooTask]:
        """Instantiate a `FlooTask` from the dictionary returned by `_find_task_files`."""
        import json

        meta_path = task_files_info["instruction_path"].parent / "meta.json"
        final_category_id = category_id
        task_id = task_files_info["task_id"]

        if meta_path.exists():
            try:
                with open(meta_path, "r") as f:
                    meta_data = json.load(f)
                    final_category_id = meta_data.get("category_id", category_id)
                    task_id = meta_data.get("task_id", task_id)
            except Exception as e:
                logger.warning(f"Failed to load meta.json from {meta_path}: {e}")

        return FlooTask(
            task_instruction_path=task_files_info["instruction_path"],
            task_verification_path=task_files_info["verification_path"],
            service="floo",
            category_id=final_category_id,
            task_id=task_id,
            task_name=task_files_info["task_id"],
        )

    def run_verification(self, task: BaseTask) -> subprocess.CompletedProcess:
        """Run verification with the Floo connection info in the environment."""
        env = os.environ.copy()

        if hasattr(task, "mcp_url") and task.mcp_url:
            env["FLOO_MCP_URL"] = task.mcp_url
        if hasattr(task, "api_key") and task.api_key:
            env["FLOO_KEY"] = task.api_key

        return subprocess.run(
            [sys.executable, str(task.task_verification_path)],
            capture_output=True,
            text=True,
            timeout=300,
            env=env,
        )

    def _format_task_instruction(self, base_instruction: str) -> str:
        """Add Floo-specific instructions."""
        return (
            base_instruction
            + "\n\nNote: Use Floo MCP tools to complete this task. "
            "The connection is already configured."
        )


class FlooStateManager(BaseStateManager):
    """State manager for the remote Floo MCP server.

    There is no local state to seed or restore: each task starts from the
    Floo account behind the API key and creates whatever apps/resources it
    needs through the MCP tools. Run benchmarks against a dedicated
    evaluation account so tasks stay isolated from real projects.
    """

    def __init__(self, api_key: str, mcp_url: str = DEFAULT_MCP_URL):
        super().__init__(service_name="floo")
        self.api_key = api_key
        self.mcp_url = (mcp_url or DEFAULT_MCP_URL).rstrip("/")

    def _create_initial_state(self, task: BaseTask) -> Optional[InitialStateInfo]:
        """No seeding needed; record the task run against the eval account."""
        return InitialStateInfo(
            state_id=f"floo_{task.category_id}_{task.task_id}",
            state_url=self.mcp_url,
            metadata={"mcp_url": self.mcp_url},
        )

    def _store_initial_state_info(
        self, task: BaseTask, state_info: InitialStateInfo
    ) -> None:
        """Store connection info in the task object for agent/verification access."""
        if hasattr(task, "__dict__"):
            task.mcp_url = self.mcp_url
            task.api_key = self.api_key
            task.state_id = state_info.state_id

    def _cleanup_task_initial_state(self, task: BaseTask) -> bool:
        """Nothing local to clean up.

        Resources an agent creates on Floo during a task are not tracked
        here; use a dedicated evaluation account and prune it between runs
        if a task suite needs a pristine starting point.
        """
        return True

    def _cleanup_single_resource(self, resource: Dict[str, Any]) -> bool:
        logger.debug(f"Cleanup for {resource['type']} {resource['id']} (remote, skipped)")
        return True

    def get_service_config_for_agent(self) -> dict:
        """Configuration passed to the agent's MCP HTTP client."""
        return {
            "api_key": self.api_key,
            "mcp_url": self.mcp_url,
        }

    def set_verification_environment(self, messages_path: str = None) -> None:
        """Expose the Floo connection to verification scripts."""
        super().set_verification_environment(messages_path)
        os.environ["FLOO_KEY"] = self.api_key
        os.environ["FLOO_MCP_URL"] = self.mcp_url


class FlooLoginHelper(BaseLoginHelper):
    """Validates the Floo API key against the remote MCP endpoint."""

    def __init__(self, api_key: str, mcp_url: str = DEFAULT_MCP_URL):
        super().__init__()
        self.api_key = api_key
        self.mcp_url = (mcp_url or DEFAULT_MCP_URL).rstrip("/")

    def login(self, **kwargs) -> bool:
        """Send an MCP ``initialize`` request to check key + endpoint.

        Returns:
            bool: True if the endpoint accepts the API key.
        """
        try:
            logger.info(f"Testing connection to Floo MCP server: {self.mcp_url}")
            response = requests.post(
                self.mcp_url,
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                    "Accept": "application/json, text/event-stream",
                },
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-03-26",
                        "capabilities": {},
                        "clientInfo": {"name": "MCPMark", "version": "1.0"},
                    },
                },
                timeout=15,
            )

            if response.status_code == 200:
                logger.info("✓ Floo API key authentication successful")
                return True
            if response.status_code in (401, 403):
                logger.error("✗ Invalid Floo API key (set FLOO_KEY in .mcp_env)")
                return False

            logger.error(
                f"✗ Floo MCP endpoint returned {response.status_code}: "
                f"{response.text[:200]}"
            )
            return False

        except requests.exceptions.Timeout:
            logger.error(f"Connection timeout to Floo MCP server: {self.mcp_url}")
            return False
        except requests.exceptions.ConnectionError:
            logger.error(f"Cannot connect to Floo MCP server: {self.mcp_url}")
            return False
        except Exception as e:
            logger.error(f"Unexpected error during Floo authentication: {e}")
            return False

    def is_connected(self) -> bool:
        """Check if we can connect to the Floo MCP server."""
        return self.login()

    def get_connection_params(self) -> Dict[str, Any]:
        """Get connection parameters (without API key)."""
        return {"mcp_url": self.mcp_url}
