"""Inkloop — one local task, its nodes, and threaded feedback."""
__version__ = "0.1.0"

from .cli import InkloopCLI, TaskFormatter, main
from .db import Database
from .domain import SyncConflict, SyncConflictError
from .files import ArtifactContent, ArtifactFileService, ArtifactMeta
from .installer import InstallResult, StandaloneInstaller, UninstallResult
from .models import ArtifactService, CommentService, RequirementWorkflow, TaskService
from .projects import ProjectContext, ProjectEntry, ProjectManager, ProjectRegistry
from .server import InkloopRequestHandler, InkloopServer, server
from .skill_docs import SkillActionResult, SkillInstaller
from .sync import SyncConfig, SyncManager

__all__ = [
    "__version__",
    "ArtifactContent",
    "ArtifactFileService",
    "ArtifactMeta",
    "ArtifactService",
    "CommentService",
    "Database",
    "InkloopCLI",
    "InkloopRequestHandler",
    "InkloopServer",
    "InstallResult",
    "ProjectContext",
    "ProjectEntry",
    "ProjectManager",
    "ProjectRegistry",
    "RequirementWorkflow",
    "SkillActionResult",
    "SkillInstaller",
    "StandaloneInstaller",
    "SyncConfig",
    "SyncConflict",
    "SyncConflictError",
    "SyncManager",
    "TaskFormatter",
    "TaskService",
    "UninstallResult",
    "main",
    "server",
]
