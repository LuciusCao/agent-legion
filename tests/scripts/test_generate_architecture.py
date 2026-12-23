from pathlib import Path

from scripts.generate_architecture import (
    AUTO_END,
    AUTO_START,
    extract_config,
    extract_fastapi_routes,
    extract_frontend_routes,
    extract_models,
    replace_section,
)

# ---------------------------------------------------------------------------
# replace_section
# ---------------------------------------------------------------------------


def test_replace_section_with_markers():
    content = f"# Title\n\n{AUTO_START}\nold\n{AUTO_END}\n\nfooter"
    result = replace_section(content, "new")
    assert "new" in result
    assert "old" not in result
    assert AUTO_START in result
    assert AUTO_END in result


def test_replace_section_with_todo_placeholder():
    content = (
        "# Title\n\n## API Surface / Interface\n\n<!-- TODO: 阶段 2 由 AST 自动生成 -->\n\nfooter"
    )
    result = replace_section(content, "generated")
    assert "generated" in result
    assert "TODO" not in result
    assert AUTO_START in result
    assert AUTO_END in result


def test_replace_section_inserts_at_api_surface():
    content = "# Title\n\n## API Surface / Interface\n\nfooter"
    result = replace_section(content, "generated")
    assert "generated" in result
    assert AUTO_START in result
    assert AUTO_END in result


def test_replace_section_missing_heading_raises():
    content = "# Title\n\nfoo\n"
    try:
        replace_section(content, "generated")
        raise AssertionError("Expected ValueError")
    except ValueError as e:
        assert "API Surface / Interface" in str(e)


# ---------------------------------------------------------------------------
# Backend extraction
# ---------------------------------------------------------------------------


def test_extract_fastapi_routes(tmp_path: Path):
    routes_dir = tmp_path / "server" / "app" / "routes"
    routes_dir.mkdir(parents=True)
    (routes_dir / "videos.py").write_text("""
def create_videos_router():
    router = APIRouter(prefix="/videos")

    @router.get("")
    def list_videos():
        pass

    @router.post("/{video_id}")
    def create_video():
        pass

    @router.post("/upload")
    async def upload_video():
        pass
""")

    result = extract_fastapi_routes(tmp_path)
    assert "list_videos" in result
    assert "upload_video" in result
    assert "`/videos`" in result
    assert "`/videos/{video_id}`" in result
    assert "`/videos/upload`" in result
    assert "POST" in result


def test_extract_models(tmp_path: Path):
    app_dir = tmp_path / "server" / "app"
    app_dir.mkdir(parents=True)
    (app_dir / "records.py").write_text("""
from typing import TypedDict

class VideoRecord(TypedDict):
    id: str
    title: str
""")

    result = extract_models(tmp_path)
    assert "VideoRecord" in result
    assert "TypedDict" in result
    assert "id: str" in result


def test_package_share_lifecycle_routes_have_exact_static_paths():
    result = extract_fastapi_routes(Path(__file__).resolve().parents[2])
    base = "/workspaces/{workspace_id}/packages/{package_id:int}"
    expected = (
        ("GET", f"{base}/share-targets", "list_package_share_targets"),
        (
            "POST",
            f"{base}/share-targets/{{target_workspace_id}}/revoke-operations",
            "create_package_share_revoke_operation",
        ),
        (
            "GET",
            f"{base}/share-target-operations/{{operation_id}}",
            "get_package_share_lifecycle_operation",
        ),
        (
            "POST",
            f"{base}/share-target-operations/{{operation_id}}/confirm",
            "confirm_package_share_revoke_operation",
        ),
    )
    for method, path, function in expected:
        assert (
            f"| {method} | `{path}` | `{function}` | routes/package_share_lifecycle.py |" in result
        )


# ---------------------------------------------------------------------------
# Frontend extraction
# ---------------------------------------------------------------------------


def test_extract_frontend_routes(tmp_path: Path):
    src_dir = tmp_path / "frontend" / "src"
    src_dir.mkdir(parents=True)
    (src_dir / "AppRoutes.tsx").write_text("""
<Route path="/" element={<ListPage />} />
<Route path="/about" element={<AboutPage />} />
""")

    result = extract_frontend_routes(tmp_path)
    assert "ListPage" in result
    assert "AboutPage" in result
    assert "`/about`" in result


# ---------------------------------------------------------------------------
# Config extraction
# ---------------------------------------------------------------------------


def test_extract_config(tmp_path: Path):
    """All runtime split yaml files are retired: the composed config is empty."""
    (tmp_path / "config").mkdir()

    result = extract_config(tmp_path)
    assert "退役" in result
    assert "AGENT_LEGION_DATABASE_URL" in result


def test_extract_config_retired_split_file_is_an_error(tmp_path: Path):
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    (config_dir / "agent_legion.yaml").write_text("asr: {provider: auto}\n")

    result = extract_config(tmp_path)
    assert "Could not parse configuration" in result
