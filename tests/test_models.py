import math

import pytest
import trimesh

W, D, H, T = 60, 40, 25, 2.5
VOLUMES = {
    "enclosure": W * D * H - (W - 2 * T) * (D - 2 * T) * (H - T),
    "bracket": W * (D * T + (H - T) * T),
    "box": W * D * H,
    "cylinder": math.pi * 30**2 * H,
    "tube": math.pi * (30**2 - 27.5**2) * H,
}


@pytest.mark.parametrize("shape", VOLUMES)
def test_shape_is_one_solid_on_the_bed(client, shape):
    res = client.post("/api/models/generate", json={"name": shape, "shape": shape})
    data = client.get(res.json()["url"]).content
    mesh = trimesh.load(trimesh.util.wrap_as_stream(data), file_type="stl")
    assert mesh.is_watertight and mesh.is_winding_consistent
    assert len(mesh.split(only_watertight=False)) == 1
    assert mesh.volume == pytest.approx(VOLUMES[shape], rel=0.005)
    depth = D if shape in ("enclosure", "bracket", "box") else W
    assert mesh.bounds[0] == pytest.approx([-W / 2, -depth / 2, 0], abs=0.1)
    assert mesh.bounds[1] == pytest.approx([W / 2, depth / 2, H], abs=0.1)


def test_model_overwrite_is_explicit(srv, client, monkeypatch):
    body = {"name": "case"}
    assert client.post("/api/models/generate", json=body).status_code == 200
    assert client.post("/api/models/generate", json={**body, "width": 90}).status_code == 409
    assert client.post("/api/models/generate", json={**body, "width": 90, "overwrite": True}).status_code == 200
    monkeypatch.setattr(srv, "ask_confirmation", lambda text: False)
    assert "отменено" in srv.generate_3d_model("case")


def test_reserved_name(client):
    assert client.post("/api/models/generate", json={"name": "CON"}).json()["filename"] == "CON_model.stl"


def test_module_scripts_have_js_type(client):
    res = client.get("/static/three/three.module.min.js")
    assert res.status_code == 200 and "javascript" in res.headers["content-type"]


@pytest.mark.parametrize("name", ["../../../x.stl", "sg90.py", ".."])
def test_model_file_stays_inside(client, name):
    assert client.get("/api/models/file", params={"filename": name}).status_code == 404


def test_model_upload_delete_and_part_spec(srv, client):
    import base64

    stl = trimesh.creation.box(extents=[10, 10, 10]).export(file_type="stl")
    b64 = base64.b64encode(stl).decode("ascii")

    # Плохое расширение отклоняется
    assert client.post("/api/models/upload", json={"filename": "bad.exe", "data_b64": b64}).status_code == 400

    # Загрузка, защита от перезаписи, удаление
    up = client.post("/api/models/upload", json={"filename": "my_box.stl", "data_b64": b64})
    assert up.status_code == 200 and up.json()["filename"] == "my_box.stl"
    assert client.post("/api/models/upload", json={"filename": "my_box.stl", "data_b64": b64}).status_code == 409
    assert client.post("/api/models/upload", json={"filename": "my_box.stl", "data_b64": b64, "overwrite": True}).status_code == 200
    assert client.delete("/api/models/file", params={"project_slug": "_general", "filename": "my_box.stl"}).status_code == 200
    assert client.get("/api/models/file", params={"project_slug": "_general", "filename": "my_box.stl"}).status_code == 404

    # part_spec возвращается для детали из design_part и удаляется вместе с файлом
    srv.design_part("hook", "крючок")
    models = client.get("/api/models").json()["models"]
    hook = next(m for m in models if m["filename"] == "крючок.stl")
    assert hook["part_spec"]["part"] == "hook"
    assert client.delete("/api/models/file", params={"project_slug": "_general", "filename": "крючок.stl"}).status_code == 200
    assert not (srv.PROJECTS_DIR / "_general" / "models" / "крючок.json").exists()


def test_copy_model_to_project(srv, client):
    import base64

    stl = trimesh.creation.box(extents=[12, 12, 12]).export(file_type="stl")
    b64 = base64.b64encode(stl).decode("ascii")
    srv.create_project("Робот")

    up = client.post("/api/models/upload", json={"filename": "custom.stl", "data_b64": b64})
    assert up.status_code == 200

    # Copy uploaded model into another project with a new name (preserving extension)
    cp = client.post(
        "/api/models/copy",
        json={
            "source_project_slug": "_general",
            "source_filename": "custom.stl",
            "target_project_slug": "робот",
            "new_name": "robot_body",
        },
    )
    assert cp.status_code == 200
    assert cp.json()["project_slug"] == "робот"
    assert cp.json()["filename"] == "robot_body.stl"
    assert (srv.PROJECTS_DIR / "робот" / "models" / "robot_body.stl").is_file()

    # Conflict protection (409) and overwrite
    assert client.post(
        "/api/models/copy",
        json={
            "source_project_slug": "_general",
            "source_filename": "custom.stl",
            "target_project_slug": "робот",
            "new_name": "robot_body",
        },
    ).status_code == 409
    assert client.post(
        "/api/models/copy",
        json={
            "source_project_slug": "_general",
            "source_filename": "custom.stl",
            "target_project_slug": "робот",
            "new_name": "robot_body",
            "overwrite": True,
        },
    ).status_code == 200

    # Missing source returns 404
    assert client.post(
        "/api/models/copy",
        json={"source_project_slug": "_general", "source_filename": "missing.stl", "target_project_slug": "робот"},
    ).status_code == 404
