import pytest
import os
import hashlib
import json
import shutil
from models.db_model import (
    SequencingFilesUploadedTable,
    SequencingSequencerIDsTable,
    SequencingSamplesTable,
    SequencingUploadsTable,
)
from models.sequencing_upload import SequencingUpload
from tests.test_helpers import (
    _create_dummy_user_and_bucket_dependencies,
    _create_dummy_sequencing_upload,
)
from helpers.dbm import session_scope


def calculate_md5_bytes(file_bytes):
    md5_hash = hashlib.md5()
    md5_hash.update(file_bytes)
    return md5_hash.hexdigest()


def assert_uploaded_files(process_id, expected_filenames):
    with session_scope() as session:
        results = (
            session.query(
                SequencingFilesUploadedTable.original_filename,
                SequencingFilesUploadedTable.new_name,
                SequencingFilesUploadedTable.total_sequences_number,
            )
            .join(
                SequencingSequencerIDsTable,
                SequencingFilesUploadedTable.sequencerId
                == SequencingSequencerIDsTable.id,
            )
            .join(
                SequencingSamplesTable,
                SequencingSequencerIDsTable.sequencingSampleId
                == SequencingSamplesTable.id,
            )
            .filter(SequencingSamplesTable.sequencingUploadId == process_id)
            .all()
        )

        # Create a lookup by original_filename
        found_files = {row.original_filename: row for row in results}

        for filename in expected_filenames:
            assert (
                filename in found_files
            ), f"{filename} not found in uploaded files"
            row = found_files[filename]
            assert (
                row.total_sequences_number == 10000
            ), f"{filename} has incorrect sequence count: {row.total_sequences_number}"
            assert row.new_name is not None and row.new_name.endswith(
                ".fastq.gz"
            ), f"{filename} has invalid new_name: {row.new_name}"


@pytest.mark.usefixtures("app", "db_session")
def test_upload_process_common_fields_creation(
    client, db_session, mocker, app
):
    # Step 1: Create dummy user and log them in
    test_user, test_project = _create_dummy_user_and_bucket_dependencies(
        db_session
    )

    with client.session_transaction() as sess:
        sess["_user_id"] = test_user

    # Step 2: Mock Slack sending to prevent real calls
    mocker.patch("helpers.slack.send_message_to_slack", return_value=None)

    # Step 3: Submit the form
    response = client.post(
        "/upload_process_common_fields",
        data={
            "project_id": test_project,
            "using_scripps": "no",
            "other_field": "some_value",
            "process_id": "",
            "regions": json.dumps(
                [
                    {"forward_primer": "ITS3", "reverse_primer": "ITS4"},
                    {"forward_primer": "WANDA", "reverse_primer": "AML2"},
                ]
            ),
            "Sequencing_platform": "Illumina NextSeq",
        },
        follow_redirects=True,
    )

    # Step 4: Assert response is valid
    assert response.status_code == 200
    data = response.get_json()
    assert data["result"] == "ok"
    process_id = int(data["process_id"])
    assert isinstance(process_id, int)

    # Step 5: Check upload was created in DB
    upload = db_session.get(SequencingUploadsTable, process_id)
    assert upload is not None
    assert upload.project_id == test_project

    process_directory = upload.uploads_folder

    # Step 6: Upload the metadata CSV file
    test_csv_path = os.path.join(
        os.path.dirname(__file__), "test_metadata.csv"
    )

    with open(test_csv_path, "rb") as f:
        data = {
            "file": (f, "test_metadata.csv"),
            "using_scripps": "no",
            "process_id": str(process_id),
        }
        response = client.post(
            "/upload_metadata_file",
            data=data,
            content_type="multipart/form-data",
            follow_redirects=True,
        )

    assert response.status_code == 200
    json_data = response.get_json()
    assert json_data["result"]["status"] == 1

    # Verify sample IDs were created and returned
    sample_records = json_data["data"]
    assert all(
        sample.get("id") is not None for sample in sample_records if sample
    )  # ensure sample ids exist

    # Check that these sample IDs are actually in the DB
    with session_scope() as fresh_session:
        for sample in sample_records:
            sample_id = sample.get("id")
            if sample_id is not None:

                db_sample = (
                    fresh_session.query(SequencingSamplesTable)
                    .filter_by(id=sample_id)
                    .first()
                )
                assert db_sample is not None

                # Assert that 'no' (from the CSV) was normalized to 'No' in the DB
                # This verifies the normalize_row helper is working as expected
                assert db_sample.Agricultural_land == "No"
                assert db_sample.Transport_refrigeration == "No"
                assert db_sample.Drying == "No"

    # Step 7: Confirm the metadata upload
    response = client.post(
        "/sequencing_confirm_metadata",
        data={"process_id": process_id},
        follow_redirects=True,
    )

    assert response.status_code == 200
    data = response.get_json()
    assert data["result"] == 1

    # Verify in the DB that the upload is marked confirmed
    with session_scope() as fresh_session:
        upload = fresh_session.get(SequencingUploadsTable, process_id)

        assert upload is not None
        assert upload.metadata_upload_confirmed is True

    # Step 8: Upload the sequencer IDs CSV
    sequencer_ids_csv_path = os.path.join("tests", "test_sequencer_ids.csv")
    with open(sequencer_ids_csv_path, "rb") as f:
        response = client.post(
            "/upload_sequencer_ids_file",
            data={
                "file": (f, "test_sequencer_ids.csv"),
                "process_id": process_id,
            },
            content_type="multipart/form-data",
            follow_redirects=True,
        )

    assert response.status_code == 200
    data = response.get_json()
    assert "missing_sequencing_ids" in data  # This is always returned
    # Optionally assert there are none missing:
    assert data["missing_sequencing_ids"] == []

    with session_scope() as session:
        # Get all samples associated with the process_id (i.e., sequencingUploadId)
        samples = (
            session.query(SequencingSamplesTable)
            .filter(SequencingSamplesTable.sequencingUploadId == process_id)
            .all()
        )

        for sample in samples:
            sequencer_id_records = (
                session.query(SequencingSequencerIDsTable)
                .filter(
                    SequencingSequencerIDsTable.sequencingSampleId == sample.id
                )
                .all()
            )

            # Check there are exactly 2 records
            assert (
                len(sequencer_id_records) == 2
            ), f"Expected 2 records for sample ID {sample.id}, found {len(sequencer_id_records)}"

            # Check that one is for ITS2 and one is for SSU
            regions = {rec.Region for rec in sequencer_id_records}
            assert regions == {
                "ITS2",
                "SSU",
            }, f"Unexpected regions for sample ID {sample.id}: {regions}"

    # Step 9: Upload the fastq files
    file_paths = [
        "tests/fastq_files/sample1_ITS2_R1.fastq.gz",
        "tests/fastq_files/sample1_ITS2_R2.fastq.gz",
        "tests/fastq_files/sample2_ITS2_R1.fastq.gz",
        "tests/fastq_files/sample2_ITS2_R2.fastq.gz",
        "tests/fastq_files/sample1_SSU_R1.fastq.gz",
        "tests/fastq_files/sample1_SSU_R2.fastq.gz",
        "tests/fastq_files/sample2_SSU_R1_001.fastq.gz",
        "tests/fastq_files/sample2_SSU_R2_001.fastq.gz",
    ]

    chunk_size = 10 * 1024 * 1024  # 10MB chunks like your JS

    for file_path in file_paths:
        filename = os.path.basename(file_path)
        with open(file_path, "rb") as f:
            file_bytes = f.read()

        # Step 1: Check filename matching
        resp = client.post(
            "/check_filename_matching",
            data={"process_id": process_id, "filename": filename},
        )
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["result"] == 1
        sequencer_ids = data.get("matching_sequencer_id")
        assert sequencer_ids, f"No sequencer ID matched for {filename}"

        # Step 2: Calculate MD5 for whole file
        md5 = calculate_md5_bytes(file_bytes)

        # Step 3: Split into chunks
        chunks = [
            file_bytes[i : i + chunk_size]
            for i in range(0, len(file_bytes), chunk_size)
        ]

        # Step 4: Upload each chunk
        for idx, chunk in enumerate(chunks, start=1):
            # Using query params like resumable.js sends with method: 'octet'
            query_params = {
                "process_id": process_id,
                "resumableFilename": filename,
                "resumableChunkNumber": idx,
                "resumableTotalChunks": len(chunks),
                "resumableCurrentChunkSize": len(chunk),
            }
            # Send chunk as raw octet-stream (not multipart)
            url = "/sequencing_upload_chunk?" + "&".join(
                f"{k}={v}" for k, v in query_params.items()
            )
            chunk_resp = client.post(
                url,
                data=chunk,
                content_type="application/octet-stream",
            )
            assert chunk_resp.status_code == 200

        # Step 5: Finalize upload
        fileopts = {
            "process_id": process_id,
            "filename": filename,
            "filesize": len(file_bytes),
            "filechunks": len(chunks),
            "fileindex": filename,
            "sequencerId": sequencer_ids,
            "md5": md5,
        }

        finalize_resp = client.post(
            "/sequencing_file_upload_completed",
            data={
                "process_id": process_id,
                "filename": filename,
                "fileopts": json.dumps(fileopts),
            },
        )
        assert finalize_resp.status_code == 200
        finalize_data = finalize_resp.get_json()
        print(finalize_data)
        assert finalize_data["result"] == 1

    # Step 10: Force the application to calculate the total_sequences_number
    SequencingUpload.get_samples_with_sequencers_and_files(process_id)

    # Step 11: Assert each file is uploaded correctly in the DB
    assert_uploaded_files(
        process_id, [os.path.basename(p) for p in file_paths]
    )

    # Step 11b: Specifically assert the new filenames for the modified suffixes
    with session_scope() as session:
        # Query the new names for test_sample_2 SSU files
        renamed_files = (
            session.query(
                SequencingFilesUploadedTable.original_filename,
                SequencingFilesUploadedTable.new_name,
            )
            .join(
                SequencingSequencerIDsTable,
                SequencingFilesUploadedTable.sequencerId
                == SequencingSequencerIDsTable.id,
            )
            .join(
                SequencingSamplesTable,
                SequencingSequencerIDsTable.sequencingSampleId
                == SequencingSamplesTable.id,
            )
            .filter(SequencingSamplesTable.SampleID == "test_sample_2")
            .filter(SequencingSequencerIDsTable.Region == "SSU")
            .all()
        )

        name_map = {
            row.original_filename: row.new_name for row in renamed_files
        }

        # Verify that _001 was stripped and naming pattern is correct: {sample}_{region}_{read}.fastq.gz
        assert (
            name_map.get("sample2_SSU_R1_001.fastq.gz")
            == "test_sample_2_SSU_1.fastq.gz"
        )
        assert (
            name_map.get("sample2_SSU_R2_001.fastq.gz")
            == "test_sample_2_SSU_2.fastq.gz"
        )

    # Step 12: Trigger the counting of the adapters
    SequencingUpload.adapters_count(process_id)

    # Step 13: Assert adapter counts match expected
    expected_adapters = {
        "sample1_ITS2_R": {
            "fwd_read_fwd_adap": 9751,
            "rev_read_rev_adap": 9933,
            "fwd_rev_adap": 9691,
            "fwd_rev_mrg_adap": 9052,
        },
        "sample1_SSU_R": {
            "fwd_read_fwd_adap": 6626,
            "rev_read_rev_adap": 9675,
            "fwd_rev_adap": 6474,
            "fwd_rev_mrg_adap": 4825,
        },
        "sample2_SSU_R": {
            "fwd_read_fwd_adap": 8662,
            "rev_read_rev_adap": 9827,
            "fwd_rev_adap": 8533,
            "fwd_rev_mrg_adap": 7759,
        },
        "sample2_ITS2_R": {
            "fwd_read_fwd_adap": 9117,
            "rev_read_rev_adap": 9940,
            "fwd_rev_adap": 9068,
            "fwd_rev_mrg_adap": 8367,
        },
    }

    with session_scope() as session:
        results = (
            session.query(
                SequencingSequencerIDsTable.SequencerID,
                SequencingSequencerIDsTable.fwd_read_fwd_adap,
                SequencingSequencerIDsTable.rev_read_rev_adap,
                SequencingSequencerIDsTable.fwd_rev_adap,
                SequencingSequencerIDsTable.fwd_rev_mrg_adap,
            )
            .join(
                SequencingSamplesTable,
                SequencingSequencerIDsTable.sequencingSampleId
                == SequencingSamplesTable.id,
            )
            .filter(SequencingSamplesTable.sequencingUploadId == process_id)
            .all()
        )

        for row in results:
            seq_id = row.SequencerID
            assert seq_id in expected_adapters, f"{seq_id} not expected"
            expected = expected_adapters[seq_id]
            for key, expected_value in expected.items():
                actual_value = getattr(row, key)
                assert actual_value == expected_value, (
                    f"{seq_id} {key} mismatch: "
                    f"expected {expected_value}, got {actual_value}"
                )
    # Assuming process_directory is defined
    full_path = os.path.join("seq_processed", process_directory)

    # Safety check (optional but recommended in tests)
    if os.path.exists(full_path) and os.path.isdir(full_path):
        shutil.rmtree(full_path)


def test_metadata_form_renders_with_multiple_regions(
    client, db_session, mocker, app
):
    """
    GET /metadata_form must render both for a brand new upload (no
    process_id, no declared regions yet) and for an existing upload
    declaring more than two regions -- the historical hard cap this
    whole feature removes.
    """
    sequencing_upload_id, test_user, _, _ = _create_dummy_sequencing_upload(
        db_session,
        mocker,
        app,
        using_scripps="no",
        regions=json.dumps(
            [
                {"forward_primer": "ITS3", "reverse_primer": "ITS4"},
                {"forward_primer": "WANDA", "reverse_primer": "AML2"},
                {"forward_primer": "LROR", "reverse_primer": "LR5"},
            ]
        ),
    )

    with client.session_transaction() as sess:
        sess["_user_id"] = test_user

    # New-upload page (no process_id yet) must render without error.
    response = client.get("/metadata_form")
    assert response.status_code == 200

    # Existing upload with 3 declared regions.
    response = client.get(f"/metadata_form?process_id={sequencing_upload_id}")
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert html.count("region-block") >= 3
    assert "ITS2" in html
    assert "SSU" in html
    assert "LSU" in html
