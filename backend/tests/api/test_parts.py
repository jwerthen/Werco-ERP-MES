import pytest
from faker import Faker
from fastapi import status
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models.bom import BOM, BOMItem
from app.models.part import Part


@pytest.mark.api
@pytest.mark.requires_db
class TestPartsAPI:
    """Test parts API endpoints."""

    def test_list_parts_empty(self, client: TestClient, auth_headers: dict):
        """Test listing parts when none exist."""
        response = client.get("/api/v1/parts/", headers=auth_headers)
        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        assert len(data) == 0

    def test_list_parts(self, client: TestClient, auth_headers: dict, test_part: Part):
        """Test listing parts with existing data."""
        response = client.get("/api/v1/parts/", headers=auth_headers)
        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        assert len(data) == 1
        assert data[0]["part_number"] == test_part.part_number

    def test_list_parts_shows_sheet_stock_with_spaces_and_inch_marks(
        self, client: TestClient, auth_headers: dict, db_session: Session
    ):
        """A part number the COLUMN accepts must never make the part vanish from a list.

        Regression. ``PartBase.part_number`` is the ``PartNumber`` annotated type
        (3-50, ``^[A-Za-z0-9\\-_\\.#]+$``), narrower than the ``String(100)`` column on
        all three axes -- and rows the column accepts but the pattern rejects EXIST in
        production, because ``bom.py`` and ``po_upload.py`` construct ``Part(...)``
        directly and bypass the validator. Sheet and plate stock is the usual shape.

        Inherited strict, such a row could not serialize, and ``_part_to_response``'s
        ``except Exception: return None`` -- whose ``None`` both list endpoints filter
        out -- turned that into REAL STOCK BEING INVISIBLE in every list, picker and
        search, with a 200 on the read and nothing in the logs. ``GET /parts/{id}``
        returned it the whole time, so the two endpoints disagreed about whether the
        part existed.

        Constructed directly, exactly as the importers do -- going through the create
        ENDPOINT would be a different test, and would (correctly) be refused.
        """
        part = Part(
            part_number='1/4" PLATE 48 X 96',
            name="Hot Rolled Plate",
            part_type="raw_material",
            unit_of_measure="sheets",
            is_active=True,
            company_id=1,
        )
        db_session.add(part)
        db_session.commit()

        response = client.get("/api/v1/parts/", headers=auth_headers, params={"item_group": "all"})
        assert response.status_code == status.HTTP_200_OK
        numbers = [row["part_number"] for row in response.json()]
        assert '1/4" PLATE 48 X 96' in numbers, f"sheet stock hidden from the parts list: {numbers}"

        # Same helper backs the Materials list — the screen the shop actually uses for stock.
        response = client.get("/api/v1/materials/", headers=auth_headers)
        assert response.status_code == status.HTTP_200_OK
        assert '1/4" PLATE 48 X 96' in [row["part_number"] for row in response.json()]

    def test_create_part_still_refuses_an_unparseable_part_number(
        self, client: TestClient, auth_headers: dict, sample_part_data: dict
    ):
        """Relaxing the READ contract must not relax the WRITE contract.

        ``PartResponse`` carries a lenient ``part_number`` so existing rows always
        serialize; ``PartCreate`` stays on the strict ``PartNumber`` so no NEW part can
        be minted with a number the pattern rejects. A read contract describes the data
        that exists, a write contract decides what may be added — this pins that they
        stayed different jobs.
        """
        payload = {**sample_part_data, "part_number": '1/4" PLATE 48 X 96'}
        response = client.post("/api/v1/parts/", headers=auth_headers, json=payload)
        assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY

    def test_create_part(self, client: TestClient, auth_headers: dict, sample_part_data: dict):
        """Test creating a new part."""
        response = client.post("/api/v1/parts/", headers=auth_headers, json=sample_part_data)
        assert response.status_code == status.HTTP_201_CREATED
        data = response.json()
        assert data["part_number"] == sample_part_data["part_number"]
        assert data["name"] == sample_part_data["name"]
        assert data["part_type"] == sample_part_data["part_type"]

    def test_create_part_allows_customer_hash_numbers(self, client: TestClient, auth_headers: dict):
        """Customer part numbers can include # characters."""
        response = client.post(
            "/api/v1/parts/",
            headers=auth_headers,
            json={
                "part_number": "M#Z-72S-63S-QS-J-2410048-HSG",
                "name": "Miratech Housing",
                "part_type": "assembly",
                "unit_of_measure": "each",
            },
        )

        assert response.status_code == status.HTTP_201_CREATED
        assert response.json()["part_number"] == "M#Z-72S-63S-QS-J-2410048-HSG"

    def test_create_part_unauthorized(self, client: TestClient, sample_part_data: dict):
        """Test creating a part without authentication."""
        response = client.post("/api/v1/parts/", json=sample_part_data)
        assert response.status_code == status.HTTP_401_UNAUTHORIZED

    def test_get_part_by_id(self, client: TestClient, auth_headers: dict, test_part: Part):
        """Test retrieving a single part by ID."""
        response = client.get(f"/api/v1/parts/{test_part.id}", headers=auth_headers)
        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        assert data["id"] == test_part.id
        assert data["part_number"] == test_part.part_number

    def test_get_part_not_found(self, client: TestClient, auth_headers: dict):
        """Test retrieving a non-existent part."""
        response = client.get("/api/v1/parts/99999", headers=auth_headers)
        assert response.status_code == status.HTTP_404_NOT_FOUND

    def test_update_part(self, client: TestClient, auth_headers: dict, test_part: Part):
        """Test updating an existing part."""
        update_data = {"version": 0, "name": "Updated Part Name", "description": "Updated description"}
        response = client.put(f"/api/v1/parts/{test_part.id}", headers=auth_headers, json=update_data)
        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        assert data["name"] == "Updated Part Name"
        assert data["description"] == "Updated description"

    def test_search_parts(self, client: TestClient, auth_headers: dict, test_part: Part):
        """Test searching parts by number or name."""
        response = client.get(f"/api/v1/parts/?search={test_part.part_number}", headers=auth_headers)
        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        assert len(data) >= 1
        assert test_part.part_number in data[0]["part_number"]

    def test_filter_parts_by_type(self, client: TestClient, auth_headers: dict, test_part: Part):
        """Test filtering parts by type."""
        response = client.get(f"/api/v1/parts/?part_type={test_part.part_type.value}", headers=auth_headers)
        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        assert all(item["part_type"] == test_part.part_type.value for item in data)

    def test_parts_default_to_engineering_items(self, client: TestClient, auth_headers: dict, db_session: Session):
        """The engineering parts list excludes materials and supplies by default."""
        rows = [
            Part(
                part_number="ENG-001",
                name="Machined Bracket",
                part_type="manufactured",
                unit_of_measure="each",
                is_active=True,
                company_id=1,
            ),
            Part(
                part_number="ASM-001",
                name="Top Assembly",
                part_type="assembly",
                unit_of_measure="each",
                is_active=True,
                company_id=1,
            ),
            Part(
                part_number="RAW-001",
                name="Steel Sheet",
                part_type="raw_material",
                unit_of_measure="sheets",
                is_active=True,
                company_id=1,
            ),
            Part(
                part_number="HW-001",
                name="Hex Bolt",
                part_type="hardware",
                unit_of_measure="each",
                is_active=True,
                company_id=1,
            ),
            Part(
                part_number="BUY-001",
                name="Purchased Motor",
                part_type="purchased",
                unit_of_measure="each",
                is_active=True,
                company_id=1,
            ),
        ]
        db_session.add_all(rows)
        db_session.commit()

        response = client.get("/api/v1/parts/?limit=500", headers=auth_headers)
        assert response.status_code == status.HTTP_200_OK
        part_numbers = {part["part_number"] for part in response.json()}
        assert part_numbers == {"ASM-001", "ENG-001"}

        response = client.get("/api/v1/parts/?item_group=all&limit=500", headers=auth_headers)
        assert response.status_code == status.HTTP_200_OK
        part_numbers = {part["part_number"] for part in response.json()}
        assert {"ASM-001", "ENG-001", "RAW-001", "HW-001", "BUY-001"}.issubset(part_numbers)

    def test_create_part_rejects_material_types(self, client: TestClient, auth_headers: dict):
        """Engineering parts endpoint does not create material/supply records."""
        response = client.post(
            "/api/v1/parts/",
            headers=auth_headers,
            json={
                "part_number": "RAW-BLOCKED-001",
                "name": "Steel Sheet",
                "part_type": "raw_material",
                "unit_of_measure": "sheets",
            },
        )
        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_hide_active_bom_components(self, client: TestClient, auth_headers: dict, db_session: Session):
        """Parts used in active BOMs can be hidden from the top-level parts list."""
        assembly = Part(
            part_number="ASM-HIDE-001",
            name="Top Assembly",
            part_type="assembly",
            unit_of_measure="each",
            is_active=True,
            company_id=1,
        )
        component = Part(
            part_number="CMP-HIDE-001",
            name="Nested Component",
            part_type="manufactured",
            unit_of_measure="each",
            is_active=True,
            company_id=1,
        )
        nested_assembly = Part(
            part_number="ASM-HIDE-SUB-001",
            name="Nested Assembly",
            part_type="assembly",
            unit_of_measure="each",
            is_active=True,
            company_id=1,
        )
        db_session.add_all([assembly, component, nested_assembly])
        db_session.flush()

        bom = BOM(
            part_id=assembly.id,
            revision="A",
            status="released",
            is_active=True,
            company_id=1,
        )
        db_session.add(bom)
        db_session.flush()
        db_session.add(
            BOMItem(
                bom_id=bom.id,
                component_part_id=component.id,
                item_number=10,
                quantity=1,
                item_type="make",
                line_type="component",
                company_id=1,
            )
        )
        db_session.add(
            BOMItem(
                bom_id=bom.id,
                component_part_id=nested_assembly.id,
                item_number=20,
                quantity=1,
                item_type="make",
                line_type="component",
                company_id=1,
            )
        )
        db_session.commit()

        response = client.get(
            "/api/v1/parts/?include_bom_components=false&limit=500",
            headers=auth_headers,
        )
        assert response.status_code == status.HTTP_200_OK
        part_numbers = {part["part_number"] for part in response.json()}
        assert assembly.part_number in part_numbers
        assert component.part_number not in part_numbers

        response = client.get(
            "/api/v1/parts/?include_bom_components=true&limit=500",
            headers=auth_headers,
        )
        assert response.status_code == status.HTTP_200_OK
        part_numbers = {part["part_number"] for part in response.json()}
        assert assembly.part_number in part_numbers
        assert component.part_number in part_numbers

        response = client.get(
            "/api/v1/parts/?top_level_only=true&part_type=assembly&limit=500",
            headers=auth_headers,
        )
        assert response.status_code == status.HTTP_200_OK
        part_numbers = {part["part_number"] for part in response.json()}
        assert assembly.part_number in part_numbers
        assert nested_assembly.part_number not in part_numbers


@pytest.mark.api
@pytest.mark.requires_db
class TestPartFixtureNameValidity:
    """Regression guard for the random-fixture-data flake.

    Bare ``fake.word()`` returns a 1-character word (e.g. "a", "I") ~0.2% of the
    time. The ``test_part`` fixture builds a ``Part`` directly via the SQLAlchemy
    model (no Pydantic validation), but ``GET /api/v1/parts/{id}`` serializes the
    row back through ``PartResponse`` whose ``name`` field requires
    ``min_length=2`` -- so a 1-char name made the endpoint raise
    ``ResponseValidationError`` (a 500) intermittently in CI. The seeds below all
    previously produced a 1-char ``fake.word()`` for the fixture's call sequence
    (pyint -> word); 335 is the seed from the original CI investigation.

    These tests re-seed Faker *inside* the test (overriding the autouse
    determinism guard for this body) to force the historically-bad data shape,
    proving the fixture now always yields a schema-valid name.
    """

    BAD_WORD_SEEDS = [335, 475, 521, 1074, 1496]

    @pytest.mark.parametrize("seed", BAD_WORD_SEEDS)
    def test_test_part_fixture_name_is_schema_valid(self, seed: int, request: pytest.FixtureRequest):
        """The test_part fixture name is always >= 2 chars, even under bad seeds."""
        Faker.seed(seed)
        part = request.getfixturevalue("test_part")
        assert len(part.name) >= 2, f"seed {seed} produced too-short part name {part.name!r}"

    @pytest.mark.parametrize("seed", BAD_WORD_SEEDS)
    def test_get_part_by_id_returns_200_under_bad_seed(
        self, seed: int, client: TestClient, auth_headers: dict, request: pytest.FixtureRequest
    ):
        """GET /parts/{id} round-trips through PartResponse without a 500 under bad seeds."""
        Faker.seed(seed)
        part = request.getfixturevalue("test_part")
        response = client.get(f"/api/v1/parts/{part.id}", headers=auth_headers)
        assert response.status_code == status.HTTP_200_OK, response.text
        data = response.json()
        assert data["id"] == part.id
        assert len(data["name"]) >= 2

    @pytest.mark.parametrize("seed", BAD_WORD_SEEDS)
    def test_create_part_returns_201_under_bad_seed(
        self, seed: int, client: TestClient, auth_headers: dict, request: pytest.FixtureRequest
    ):
        """POST /parts validates sample_part_data through PartCreate without a 422 under bad seeds."""
        Faker.seed(seed)
        sample_part_data = request.getfixturevalue("sample_part_data")
        response = client.post("/api/v1/parts/", headers=auth_headers, json=sample_part_data)
        assert response.status_code == status.HTTP_201_CREATED, response.text


@pytest.mark.api
@pytest.mark.requires_db
class TestMaterialsAPI:
    """Test materials and supplies API endpoints."""

    def test_list_materials_only(self, client: TestClient, auth_headers: dict, db_session: Session):
        rows = [
            Part(
                part_number="ENG-MAT-001",
                name="Machined Bracket",
                part_type="manufactured",
                unit_of_measure="each",
                is_active=True,
                company_id=1,
            ),
            Part(
                part_number="RAW-MAT-001",
                name="Aluminum Sheet",
                part_type="raw_material",
                unit_of_measure="sheets",
                is_active=True,
                company_id=1,
            ),
            Part(
                part_number="HW-MAT-001",
                name="Washer",
                part_type="hardware",
                unit_of_measure="each",
                is_active=True,
                company_id=1,
            ),
            Part(
                part_number="CON-MAT-001",
                name="Primer",
                part_type="consumable",
                unit_of_measure="gallons",
                is_active=True,
                company_id=1,
            ),
            Part(
                part_number="BUY-MAT-001",
                name="Purchased Pump",
                part_type="purchased",
                unit_of_measure="each",
                is_active=True,
                company_id=1,
            ),
        ]
        db_session.add_all(rows)
        db_session.commit()

        response = client.get("/api/v1/materials/?limit=500", headers=auth_headers)
        assert response.status_code == status.HTTP_200_OK
        part_numbers = {part["part_number"] for part in response.json()}
        assert part_numbers == {"BUY-MAT-001", "CON-MAT-001", "HW-MAT-001", "RAW-MAT-001"}

    def test_create_material_rejects_engineering_types(self, client: TestClient, auth_headers: dict):
        response = client.post(
            "/api/v1/materials/",
            headers=auth_headers,
            json={
                "part_number": "ASM-BLOCKED-001",
                "name": "Assembly",
                "part_type": "assembly",
                "unit_of_measure": "each",
            },
        )
        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_update_material_rejects_engineering_types(
        self, client: TestClient, auth_headers: dict, db_session: Session
    ):
        material = Part(
            part_number="RAW-UPD-001",
            name="Steel Sheet",
            part_type="raw_material",
            unit_of_measure="sheets",
            is_active=True,
            company_id=1,
        )
        db_session.add(material)
        db_session.commit()

        response = client.put(
            f"/api/v1/materials/{material.id}",
            headers=auth_headers,
            json={"version": 0, "part_type": "manufactured"},
        )
        assert response.status_code == status.HTTP_400_BAD_REQUEST


@pytest.mark.api
@pytest.mark.requires_db
class TestPartsValidation:
    """Test part validation."""

    def test_create_part_missing_required_fields(self, client: TestClient, auth_headers: dict):
        """Test creating a part with missing required fields."""
        invalid_data = {"name": "Test Part"}
        response = client.post("/api/v1/parts/", headers=auth_headers, json=invalid_data)
        assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT

    def test_create_part_duplicate_number(self, client: TestClient, auth_headers: dict, test_part: Part):
        """Test creating a part with duplicate number."""
        duplicate_data = {
            "part_number": test_part.part_number,
            "name": "Another Part",
            "part_type": "manufactured",
            "unit_of_measure": "each",
        }
        response = client.post("/api/v1/parts/", headers=auth_headers, json=duplicate_data)
        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_invalid_part_type(self, client: TestClient, auth_headers: dict):
        """Test creating a part with invalid type."""
        invalid_data = {
            "part_number": "P-INVALID-001",
            "name": "Test Part",
            "part_type": "invalid_type",
            "unit_of_measure": "each",
        }
        response = client.post("/api/v1/parts/", headers=auth_headers, json=invalid_data)
        assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
