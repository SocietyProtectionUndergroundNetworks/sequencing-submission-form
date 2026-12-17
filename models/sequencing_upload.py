import datetime
import random
import string
import logging
import os
import json
import shutil
import csv
import re
import pandas as pd
from unidecode import unidecode
from collections import defaultdict
from helpers.dbm import session_scope
from helpers.lotus2 import parse_lotus2_read_stats
from helpers.fastqc import init_create_fastqc_report, check_fastqc_report
from helpers.metadata_check import (
    get_sequences_based_on_primers,
    build_region_primer_dict,
    find_invalid_lotus_sample_ids,
)
from helpers.bucket import (
    check_file_exists_in_bucket,
    calculate_md5,
    init_download_file_from_bucket,
)
from models.db_model import (
    ResolveEcoregionsTable,
    SequencingUploadsTable,
    SequencingUploadRegionsTable,
    SequencingSamplesTable,
    SequencingSequencerIDsTable,
    SequencingFilesUploadedTable,
    SequencingAnalysisTable,
    SequencingAnalysisTypesTable,
    SequencingSamplePhotoTable,
    Taxonomy,
    UserTable,
    OTU,
)
from models.sequencing_analysis import SequencingAnalysis
from models.taxonomy import TaxonomyManager
from models.sequencing_analysis_type import SequencingAnalysisType
from models.sequencing_files_uploaded import SequencingFileUploaded
from helpers.bucket import init_bucket_chunked_upload_v2
from pathlib import Path
from flask_login import current_user
from sqlalchemy.orm import joinedload
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy import desc, func, text, or_, and_, case


# Get the logger instance from app.py
logger = logging.getLogger("my_app_logger")  # Use the same name as in app.py


class SequencingUpload:
    def __init__(self, **kwargs):
        self.__dict__.update(kwargs)
        self.nr_files_per_sequence = 2
        self.regions = []

    @classmethod
    def get(cls, id):
        with session_scope() as session:

            upload_db = (
                session.query(SequencingUploadsTable).filter_by(id=id).first()
            )

            if not upload_db:
                return None

            # Assuming upload_db is an instance of some SQLAlchemy model
            upload_db_dict = upload_db.__dict__

            # Remove keys starting with '_'
            filtered_dict = {
                key: value
                for key, value in upload_db_dict.items()
                if not key.startswith("_")
            }

            # Create an instance of SequencingUpload using the dictionary
            upload = cls(**filtered_dict)

            upload.nr_files_per_sequence = cls.determine_nr_files_per_sequence(
                filtered_dict["Sequencing_platform"]
            )

            # Calculate the number of regions
            region_primers = cls._get_region_primers(
                session, filtered_dict["id"]
            )
            locked_regions = cls._get_regions_with_sequencer_ids(
                session, filtered_dict["id"]
            )
            for entry in region_primers:
                entry["has_sequencer_ids"] = entry["region"] in locked_regions
            upload.region_primers = region_primers
            upload.regions = [
                r["region"] for r in region_primers if r["region"]
            ]
            upload.nr_regions = len(upload.regions)

            # Convert the instance to a dictionary
            # including the custom attribute
            upload_dict = upload.__dict__

            return upload_dict

    @classmethod
    def get_all(cls, user_id=None):
        with session_scope() as session:

            query = session.query(SequencingUploadsTable, UserTable).join(
                UserTable, SequencingUploadsTable.user_id == UserTable.id
            )

            if user_id is not None:
                query = query.filter(SequencingUploadsTable.user_id == user_id)

            upload_dbs = query.order_by(desc(SequencingUploadsTable.id)).all()

            # Precompute the missing adapters count
            # grouped by sequencingUploadId
            missing_adapters_counts = (
                session.query(
                    SequencingSamplesTable.sequencingUploadId,
                    func.count(SequencingSamplesTable.id).label("cnt"),
                )
                .join(
                    SequencingSequencerIDsTable,
                    SequencingSamplesTable.id
                    == SequencingSequencerIDsTable.sequencingSampleId,
                )
                .filter(
                    or_(
                        SequencingSequencerIDsTable.fwd_read_fwd_adap.is_(
                            None
                        ),
                        SequencingSequencerIDsTable.rev_read_rev_adap.is_(
                            None
                        ),
                        SequencingSequencerIDsTable.fwd_rev_adap.is_(None),
                        SequencingSequencerIDsTable.fwd_rev_mrg_adap.is_(None),
                    )
                )
                .group_by(SequencingSamplesTable.sequencingUploadId)
                .all()
            )

            # Convert to a dictionary for quick lookup
            missing_adapters_dict = {
                upload_id: count
                for upload_id, count in missing_adapters_counts
            }

            uploads = []
            for upload_db, user in upload_dbs:
                upload_db_dict = upload_db.__dict__
                user_dict = user.__dict__

                filtered_dict = {
                    key: value
                    for key, value in upload_db_dict.items()
                    if not key.startswith("_")
                }

                upload = cls(**filtered_dict)

                upload.nr_files_per_sequence = (
                    cls.determine_nr_files_per_sequence(
                        filtered_dict["Sequencing_platform"]
                    )
                )

                # Calculate the total size of the uploads folder and
                # count the fastq files
                upload.total_uploads_file_size = 0
                upload.nr_fastq_files = 0  # Count of files on disk
                uploads_folder = filtered_dict["uploads_folder"]
                if uploads_folder:
                    full_path = os.path.join("seq_processed", uploads_folder)
                    # Check existence silently
                    if os.path.exists(full_path) and os.path.isdir(full_path):
                        total_size, fastq_count = cls.get_directory_size(
                            full_path
                        )
                        upload.total_uploads_file_size = total_size
                        upload.nr_fastq_files = fastq_count
                    else:
                        # Silently set to 0 if directory is missing
                        upload.total_uploads_file_size = 0
                        upload.nr_fastq_files = 0

                # Calculate the number of files reported by the database
                db_reported_files = cls._get_uploaded_files_for_upload(
                    session, filtered_dict["id"]
                )
                upload.nr_fastq_files_db_reported = len(db_reported_files)

                # Calculate the number of regions
                region_primers = cls._get_region_primers(
                    session, filtered_dict["id"]
                )
                upload.region_primers = region_primers
                upload.regions = [
                    r["region"] for r in region_primers if r["region"]
                ]
                upload.nr_regions = len(upload.regions)

                # Count the number of samples associated with this upload
                nr_samples = (
                    session.query(SequencingSamplesTable)
                    .filter_by(sequencingUploadId=filtered_dict["id"])
                    .count()
                )
                upload.nr_samples = nr_samples

                analysis_all = SequencingAnalysis.get_by_upload(upload.id)

                # Extract the analysis type IDs from the
                # existing analyses for easier lookup
                existing_analysis_type_ids = {
                    analysis["analysisTypeId"] for analysis in analysis_all
                }

                # Initialize the analysis structure grouped by region
                upload.analysis = {}

                for region in upload.regions:
                    if uploads_folder:
                        # Get the required analyses for the current region
                        required_analyses = (
                            SequencingAnalysisType.get_all_by_region(region)
                        )

                        # Initialize a list to store analyses
                        # for the current region
                        region_analyses = []

                        # Because plural of analysis had to
                        # be so close as to be confusing!
                        for required_one_analysis in required_analyses:

                            # Set up the basic structure for the analysis item
                            upload_required_analysis = {
                                "analysis_type_id": required_one_analysis[
                                    "id"
                                ],
                                "analysis_id": None,
                                "analysis_type_name": required_one_analysis[
                                    "name"
                                ],
                                "lotus2_status": None,
                                "lotus2_phyloseq_file_exists": False,
                                "rscripts_status": None,
                                "rscripts_phyloseq_file_exists": False,
                                "richness_file_exists": False,
                            }

                            if (
                                required_one_analysis["id"]
                                in existing_analysis_type_ids
                            ):
                                # Find the corresponding existing
                                # analysis to get the status
                                matching_analysis = next(
                                    (
                                        a
                                        for a in analysis_all
                                        if a["analysisTypeId"]
                                        == required_one_analysis["id"]
                                    ),
                                    None,
                                )

                                # If a match is found, set the status
                                if matching_analysis:
                                    upload_required_analysis[
                                        "lotus2_status"
                                    ] = matching_analysis["lotus2_status"]
                                    upload_required_analysis[
                                        "rscripts_status"
                                    ] = matching_analysis["rscripts_status"]
                                    upload_required_analysis["analysis_id"] = (
                                        matching_analysis["id"]
                                    )

                            # Construct the phyloseq file path for lotus2 and
                            # check if it exists
                            lotus2_phyloseq_file = os.path.join(
                                "seq_processed",
                                uploads_folder,
                                "lotus2_report",
                                required_one_analysis["name"],
                                "phyloseq.Rdata",
                            )
                            upload_required_analysis[
                                "lotus2_phyloseq_file_exists"
                            ] = os.path.isfile(lotus2_phyloseq_file)

                            # Construct the phyloseq file path
                            # for rscripts and check if it exists
                            rscripts_phyloseq_file = os.path.join(
                                "seq_processed",
                                uploads_folder,
                                "r_output",
                                required_one_analysis["name"],
                                "physeq_decontam.Rdata",
                            )
                            upload_required_analysis[
                                "rscripts_phyloseq_file_exists"
                            ] = os.path.isfile(rscripts_phyloseq_file)

                            richness_file = os.path.join(
                                "seq_processed",
                                uploads_folder,
                                "r_output",
                                required_one_analysis["name"],
                                "metadata_chaorichness.csv",
                            )
                            upload_required_analysis[
                                "richness_file_exists"
                            ] = os.path.isfile(richness_file)

                            # Append this analysis to the current region's list
                            region_analyses.append(upload_required_analysis)

                        # Store the analyses for this region in
                        # the main upload analysis structure
                        upload.analysis[region] = region_analyses

                # Count the number of sequencer IDs associated with this upload
                nr_sequencer_ids = (
                    session.query(SequencingSequencerIDsTable)
                    .join(
                        SequencingSamplesTable,
                        SequencingSamplesTable.id
                        == SequencingSequencerIDsTable.sequencingSampleId,
                    )
                    .filter(
                        SequencingSamplesTable.sequencingUploadId
                        == filtered_dict["id"]
                    )
                    .count()
                )
                upload.nr_sequencer_ids = nr_sequencer_ids

                # Add user name and email to the upload dictionary
                upload.user_name = user_dict["name"]
                upload.user_email = user_dict["email"]

                upload_dict = upload.__dict__
                uploads.append(upload_dict)

                # Add count of sequencer IDs with missing adapters
                upload.missing_adapter_sequencer_ids = (
                    missing_adapters_dict.get(upload.id, 0)
                )

            return uploads

    @staticmethod
    def get_directory_size(directory):
        """
        Calculates the total size of files and counts FASTQ files
        ONLY in the specified directory, not in its subdirectories.

        Args:
            directory (str): The path to the directory to scan.

        Returns:
            tuple: (total_size_in_bytes, fastq_file_count)
        """
        total_size = 0
        fastq_count = 0

        if not os.path.isdir(directory):
            # Handle cases where the directory might not exist or isn't a directory
            print(
                f"Warning: Directory not found or is not a directory: {directory}"
            )
            return 0, 0

        try:
            # os.listdir() gets contents of only the top-level directory
            for entry_name in os.listdir(directory):
                fp = os.path.join(directory, entry_name)

                # Ensure it's a file, not a subdirectory or other special file
                if os.path.isfile(fp):
                    total_size += os.path.getsize(fp)
                    # Check for FASTQ extensions (case-insensitive for robustness)
                    lower_f = entry_name.lower()
                    if (
                        lower_f.endswith(".fastq.gz")
                        or lower_f.endswith(".fastq")
                        or lower_f.endswith(".fq.gz")
                        or lower_f.endswith(".fq")
                    ):
                        fastq_count += 1
        except OSError as e:
            print(f"Error accessing directory '{directory}': {e}")
            # Optionally re-raise or handle more gracefully
            return 0, 0  # Or some error indicator

        return total_size, fastq_count

    @classmethod
    def _get_uploaded_files_for_upload(cls, session, sequencingUploadId):
        """
        Fetches all files associated with a given SequencingUpload ID from the database.
        This is a helper method to avoid code duplication.

        Args:
            session: The database session.
            sequencingUploadId (int): The ID of the SequencingUpload instance.

        Returns:
            list: A list of tuples, where each tuple contains
                  (SequencingFilesUploadedTable instance, sample_id, Region).
        """
        return (
            session.query(
                SequencingFilesUploadedTable,
                SequencingSamplesTable.id.label("sample_id"),
                SequencingSequencerIDsTable.Region,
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
            .filter(
                SequencingSamplesTable.sequencingUploadId == sequencingUploadId
            )
            .all()
        )

    @staticmethod
    def determine_nr_files_per_sequence(sequencing_platform):
        sequencers_expecting_pairs = [
            "Illumina NextSeq",
            "Illumina MiSeq",
            "Illumina NovaSeq",
            "Element Biosciences AVITI",
            "Other",
        ]

        # Strip whitespace
        sequencing_platform = sequencing_platform.strip()

        if sequencing_platform in sequencers_expecting_pairs:
            return 2
        return 1

    @classmethod
    def get_region(cls, forward_primer, reverse_primer):
        current_dir = os.path.dirname(__file__)
        base_dir = os.path.abspath(os.path.join(current_dir, os.pardir))
        regions_file_path = os.path.join(
            base_dir, "metadataconfig", "primer_set_regions.json"
        )

        # Load the JSON file
        with open(regions_file_path, "r") as f:
            primer_set_region = json.load(f)

        # Create a reverse lookup dictionary from primers to region names
        primer_to_region = {
            (key): value["Region"] for key, value in primer_set_region.items()
        }

        # Combine forward and reverse primer
        primer_set = f"{forward_primer}/{reverse_primer}"

        # Return the corresponding region if it exists
        return primer_to_region.get(primer_set, None)

    @staticmethod
    def _get_regions_with_sequencer_ids(session, upload_id):
        """
        Returns the set of declared region names that already have at
        least one sequencer ID recorded for this upload. Primer pairs
        resolving to these regions are locked against edit/removal --
        see update_regions().
        """
        rows = (
            session.query(SequencingSequencerIDsTable.Region)
            .join(
                SequencingSamplesTable,
                SequencingSequencerIDsTable.sequencingSampleId
                == SequencingSamplesTable.id,
            )
            .filter(SequencingSamplesTable.sequencingUploadId == upload_id)
            .distinct()
            .all()
        )
        return {row[0] for row in rows if row[0]}

    @staticmethod
    def _get_region_primers(session, upload_id):
        """
        Returns the declared regions for an upload, in declared order, as
        a list of {"region", "forward_primer", "reverse_primer"} dicts.
        """
        rows = (
            session.query(SequencingUploadRegionsTable)
            .filter_by(sequencingUploadId=upload_id)
            .order_by(SequencingUploadRegionsTable.position)
            .all()
        )
        return [
            {
                "region": row.region,
                "forward_primer": row.forward_primer,
                "reverse_primer": row.reverse_primer,
            }
            for row in rows
        ]

    @classmethod
    def get_regions(cls, process_id=None):
        """
        Returns the list of declared region names for an upload (in
        declared order), including "Other" entries for regions declared
        with no primer pair. Returns [] when process_id is None (e.g. the
        new-upload form, before anything has been declared yet).
        """
        if process_id is None:
            return []

        with session_scope() as session:
            region_primers = cls._get_region_primers(session, process_id)

        regions = []
        for entry in region_primers:
            forward_primer = entry["forward_primer"]
            reverse_primer = entry["reverse_primer"]
            if forward_primer == "" and reverse_primer == "":
                regions.append("Other")
            elif entry["region"]:
                regions.append(entry["region"])
        return regions

    @classmethod
    def get_samples(self, sequencingUploadId):
        # Connect to the database and create a session
        with session_scope() as session:

            # Fetch related samples
            samples = (
                session.query(
                    SequencingSamplesTable,
                    ResolveEcoregionsTable.ecoregion_name.label(
                        "ResolveEcoregion"
                    ),
                )
                .outerjoin(
                    ResolveEcoregionsTable,
                    SequencingSamplesTable.resolve_ecoregion_id
                    == ResolveEcoregionsTable.id,
                )
                .filter(
                    SequencingSamplesTable.sequencingUploadId
                    == sequencingUploadId
                )
                .all()
            )

            # Precompute photo counts grouped by sample, so we don't
            # run a per-sample query for it below
            photo_counts = dict(
                session.query(
                    SequencingSamplePhotoTable.sequencing_sample_id,
                    func.count(SequencingSamplePhotoTable.id),
                )
                .join(
                    SequencingSamplesTable,
                    SequencingSamplesTable.id
                    == SequencingSamplePhotoTable.sequencing_sample_id,
                )
                .filter(
                    SequencingSamplesTable.sequencingUploadId
                    == sequencingUploadId
                )
                .group_by(SequencingSamplePhotoTable.sequencing_sample_id)
                .all()
            )

            # Define the as_dict method within this function
            def as_dict(instance):
                """Convert SQLAlchemy model instance to a dictionary."""
                return {
                    column.name: getattr(instance, column.name)
                    for column in instance.__table__.columns
                }

            # Convert each sample instance to a dictionary and add otu_counts
            samples_list = []
            for sample, ecoregion_name in samples:  # ✅ Unpack tuple properly
                sample_data = as_dict(sample)  # Convert sample to dictionary
                sample_data["ResolveEcoregion"] = (
                    ecoregion_name  # Add ecoregion text
                )

                sample_id = sample_data.get("id")  # Get the sample id
                otu_counts = {}

                # Query to get the counts grouped by analysis
                # type name and analysis_type_id
                counts = (
                    session.query(
                        SequencingAnalysisTypesTable.name,
                        func.count(Taxonomy.id),
                        SequencingAnalysisTypesTable.id,
                    )
                    .join(OTU, OTU.taxonomy_id == Taxonomy.id)
                    .join(
                        SequencingAnalysisTable,
                        SequencingAnalysisTable.id
                        == OTU.sequencing_analysis_id,
                    )
                    .join(
                        SequencingAnalysisTypesTable,
                        SequencingAnalysisTypesTable.id
                        == SequencingAnalysisTable.sequencingAnalysisTypeId,
                    )
                    .filter(OTU.sample_id == sample_id)
                    .group_by(
                        SequencingAnalysisTypesTable.name,
                        SequencingAnalysisTypesTable.id,
                    )
                    .all()
                )

                # Populate the otu_counts dictionary
                for analysis_name, count, analysis_type_id in counts:
                    otu_counts[analysis_type_id] = {
                        "name": analysis_name,
                        "count": count,
                    }

                # Add the otu_counts dictionary to the sample data
                sample_data["otu_counts"] = otu_counts
                sample_data["photo_count"] = photo_counts.get(sample_id, 0)

                # Append the updated sample data to the list
                samples_list.append(sample_data)

            return samples_list

    # Fields superseded by SequencingUploadRegionsTable -- never written
    # to SequencingUploadsTable directly anymore, see create()/update_regions().
    _LEGACY_REGION_FIELDS = (
        "region_1",
        "region_1_forward_primer",
        "region_1_reverse_primer",
        "region_2",
        "region_2_forward_primer",
        "region_2_reverse_primer",
        "Sequencing_regions_number",
        "regions",
    )

    SCRIPPS_DEFAULT_REGIONS = [
        {"forward_primer": "ITS3", "reverse_primer": "ITS4"},
        {"forward_primer": "WANDA", "reverse_primer": "AML2"},
    ]

    @classmethod
    def create(cls, datadict):
        if datadict["using_scripps"] == "yes":
            regions_input = cls.SCRIPPS_DEFAULT_REGIONS
            # Default platform for Scripps/QIB uploads, unless an admin
            # explicitly picked a different one (the field is otherwise
            # hidden from non-admins, who submit it unset).
            if datadict.get("Sequencing_platform") in (None, "", "0"):
                datadict["Sequencing_platform"] = "Illumina NextSeq"
        else:
            regions_input = json.loads(datadict.get("regions") or "[]")

        with session_scope() as session:

            # Create a new instance of SequencingUploadsTable
            new_upload = SequencingUploadsTable(
                user_id=current_user.id,
            )

            # Dynamically set attributes from datadict
            boolean_yes_no_fields = (
                "using_scripps",
                "belongs_to_community",
                "permits_confirmed",
                "exclude_from_global_mapping",
            )
            for key, value in datadict.items():
                if key in cls._LEGACY_REGION_FIELDS:
                    continue
                if key in boolean_yes_no_fields:
                    value = str(value).lower() == "yes"
                if hasattr(new_upload, key):
                    setattr(new_upload, key, value)

            session.add(new_upload)
            session.commit()

            # Refresh the object to get the updated ID
            session.refresh(new_upload)

            new_upload_id = new_upload.id

            cls._set_regions(session, new_upload_id, regions_input)

            id_str = f"{new_upload_id:05}"

            # lets create a directory only for this process.
            uploads_folder = (
                id_str
                + "_"
                + datetime.datetime.now().strftime("%Y%m%d")
                + "".join(
                    random.choices(string.ascii_uppercase + string.digits, k=6)
                )
            )

            path = Path("seq_uploads", uploads_folder)
            path.mkdir(parents=True, exist_ok=True)

            new_upload.uploads_folder = uploads_folder
            session.commit()

            return new_upload_id

    @classmethod
    def _set_regions(cls, session, upload_id, regions_input):
        """
        Inserts one SequencingUploadRegionsTable row per entry in
        regions_input (a list of {"forward_primer", "reverse_primer"}
        dicts), in list order. An entry with both primers explicitly blank
        resolves to the "Other" region, matching the pre-existing
        get_regions() behaviour for a declared-but-primerless region.
        """
        for position, entry in enumerate(regions_input, start=1):
            forward_primer = entry.get("forward_primer")
            reverse_primer = entry.get("reverse_primer")
            if forward_primer == "" and reverse_primer == "":
                region = "Other"
            elif forward_primer and reverse_primer:
                region = cls.get_region(forward_primer, reverse_primer)
            else:
                region = None
            session.add(
                SequencingUploadRegionsTable(
                    sequencingUploadId=upload_id,
                    position=position,
                    region=region,
                    forward_primer=forward_primer,
                    reverse_primer=reverse_primer,
                )
            )
        session.commit()

    @classmethod
    def update_regions(cls, process_id, regions_input):
        """
        Replaces all declared regions for an existing upload with
        regions_input (same shape as create()'s). Used when editing an
        upload's project-common-data step after initial creation.

        Raises ValueError if regions_input would remove or change the
        primer pair of a region that already has sequencer IDs recorded
        for it -- once sequencer IDs exist for a primer pair, that pair
        is locked and can only be left as-is.
        """
        with session_scope() as session:
            current_entries = cls._get_region_primers(session, process_id)
            locked_regions = cls._get_regions_with_sequencer_ids(
                session, process_id
            )

        if locked_regions:
            new_pairs = {
                (entry.get("forward_primer"), entry.get("reverse_primer"))
                for entry in regions_input
            }
            for entry in current_entries:
                if entry["region"] not in locked_regions:
                    continue
                pair = (entry["forward_primer"], entry["reverse_primer"])
                if pair not in new_pairs:
                    raise ValueError(
                        "Cannot edit or remove the "
                        f"{entry['forward_primer']}/{entry['reverse_primer']}"
                        f" primer pair ({entry['region']}) -- sequencer IDs"
                        " have already been recorded for it."
                    )

        with session_scope() as session:
            session.query(SequencingUploadRegionsTable).filter_by(
                sequencingUploadId=process_id
            ).delete()
            cls._set_regions(session, process_id, regions_input)

    @classmethod
    def get_sequencer_ids(self, sequencingUploadId):
        # Connect to the database and create a session
        with session_scope() as session:

            # Query to get all SequencingSequencerIDsTable
            # entries associated with the given process_id
            sequencer_ids = (
                session.query(SequencingSequencerIDsTable)
                .join(SequencingSamplesTable)
                .join(SequencingUploadsTable)
                .filter(SequencingUploadsTable.id == sequencingUploadId)
                .all()
            )

            # Define the as_dict method within this function
            def as_dict(instance):
                """Convert SQLAlchemy model instance to a dictionary."""
                return {
                    column.name: getattr(instance, column.name)
                    for column in instance.__table__.columns
                }

            # Convert each sample instance to a dictionary
            sequencer_ids_list = [
                as_dict(sequencer_id) for sequencer_id in sequencer_ids
            ]

            return sequencer_ids_list

    @classmethod
    def get_associated_files_count(self, sequencingUploadId):
        """
        Returns the count of sequencing files associated with a specific
        sequencingUploadId by joining through the samples and sequencer ID tables.
        """
        with session_scope() as session:
            # We start at the files table and join upwards to the samples
            # to find the link to the original sequencingUploadId
            count = (
                session.query(SequencingFilesUploadedTable)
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
                .filter(
                    SequencingSamplesTable.sequencingUploadId
                    == sequencingUploadId
                )
                .count()
            )

            return count

    @classmethod
    def delete_sequencer_ids_for_upload(self, upload_id: int):
        with session_scope() as session:
            # Get all sequencer IDs linked to the upload
            sequencer_ids_subquery = (
                session.query(SequencingSequencerIDsTable.id)
                .join(
                    SequencingSamplesTable,
                    SequencingSamplesTable.id
                    == SequencingSequencerIDsTable.sequencingSampleId,
                )
                .filter(SequencingSamplesTable.sequencingUploadId == upload_id)
                .subquery()
            )

            # Delete from sequencing_sequencer_ids; cascade
            # will delete related uploaded_files
            session.query(SequencingSequencerIDsTable).filter(
                SequencingSequencerIDsTable.id.in_(sequencer_ids_subquery)
            ).delete(synchronize_session=False)

    @classmethod
    def delete_file_records_for_upload(cls, upload_id: int):
        """
        Deletes the sequencing_files_uploaded DB records for this
        upload. Does not touch local disk or the cloud bucket -- meant
        to be used alongside "Delete local files" (which removes the
        on-disk files but leaves these records behind) to also clear
        out the now-stale DB records.

        Returns the number of records deleted.
        """
        with session_scope() as session:
            file_ids_subquery = (
                session.query(SequencingFilesUploadedTable.id)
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
                .filter(SequencingSamplesTable.sequencingUploadId == upload_id)
                .subquery()
            )

            return (
                session.query(SequencingFilesUploadedTable)
                .filter(SequencingFilesUploadedTable.id.in_(file_ids_subquery))
                .delete(synchronize_session=False)
            )

    @classmethod
    def prepend_run_name_to_sequencer_ids(self, upload_id: int):
        """
        For every sequencer ID row belonging to this upload, prepends the
        row's own `sequencing_run` value (e.g. "Run_1_") to its
        SequencerID, skipping rows that already start with it (so this is
        safe to run more than once) and rows that have no sequencing_run
        set. Used when a project has multiple sequencing runs and the
        sequencer ID filenames from different runs clash.

        Returns (updated_count, skipped_no_run_count).
        """
        with session_scope() as session:
            samples_subquery = (
                session.query(SequencingSamplesTable.id)
                .filter(SequencingSamplesTable.sequencingUploadId == upload_id)
                .subquery()
            )

            base_filter = SequencingSequencerIDsTable.sequencingSampleId.in_(
                samples_subquery
            )

            has_run_name = and_(
                SequencingSequencerIDsTable.sequencing_run.isnot(None),
                SequencingSequencerIDsTable.sequencing_run != "",
            )

            skipped_no_run_count = (
                session.query(SequencingSequencerIDsTable)
                .filter(base_filter, ~has_run_name)
                .count()
            )

            prefix = func.concat(
                SequencingSequencerIDsTable.sequencing_run, "_"
            )
            # Compare via LEFT()/LENGTH() rather than LIKE, since the
            # pattern here comes from a column (the run name) rather
            # than a literal, so it can't be safely wildcard-escaped.
            already_prefixed = (
                func.left(
                    SequencingSequencerIDsTable.SequencerID,
                    func.length(prefix),
                )
                == prefix
            )

            updated_count = (
                session.query(SequencingSequencerIDsTable)
                .filter(base_filter, has_run_name, ~already_prefixed)
                .update(
                    {
                        SequencingSequencerIDsTable.SequencerID: func.concat(
                            prefix, SequencingSequencerIDsTable.SequencerID
                        )
                    },
                    synchronize_session=False,
                )
            )
            return updated_count, skipped_no_run_count

    @classmethod
    def mark_upload_confirmed_as_true(cls, process_id):
        with session_scope() as session:

            upload = (
                session.query(SequencingUploadsTable)
                .filter_by(id=process_id)
                .first()
            )

            if upload:
                upload.metadata_upload_confirmed = True
                session.commit()
                return True
            else:
                return False

    @classmethod
    def mark_upload_confirmed_as_false(cls, process_id):
        with session_scope() as session:

            upload = (
                session.query(SequencingUploadsTable)
                .filter_by(id=process_id)
                .first()
            )

            if upload:
                upload.metadata_upload_confirmed = False
                session.commit()
                return True
            else:
                return False

    @classmethod
    def validate_samples(cls, id):
        with session_scope() as session:

            # Get the upload instance
            upload = (
                session.query(SequencingUploadsTable).filter_by(id=id).first()
            )
            if not upload:
                return False  # Upload not found

            # Query to get all samples and their sequencer IDs
            samples = (
                session.query(SequencingSamplesTable)
                .options(joinedload(SequencingSamplesTable.sequencer_ids))
                .filter_by(sequencingUploadId=id)
                .all()
            )

            upload = cls.get(id)

            regions = upload["regions"]

            for sample in samples:
                sequencer_ids = (
                    sample.sequencer_ids
                )  # Assuming `sequencer_ids` is a relationship

                sample_regions = {
                    sid.Region for sid in sequencer_ids if sid.Region
                }
                if not sample_regions.issubset(set(regions)):
                    return False  # Incorrect regions

            return True

    @classmethod
    def get_missing_ssu_files(cls, sequencingUploadId):
        query = text(
            """
        SELECT ss.id, ss.SampleID
        FROM sequencing_samples AS ss
        WHERE ss.sequencingUploadId = :sequencingUploadId
        AND ss.id NOT IN (
            SELECT ss.id
            FROM sequencing_samples AS ss
            JOIN sequencing_sequencer_ids
                AS ssi ON ssi.sequencingSampleId = ss.id
            JOIN sequencing_files_uploaded
                AS sfu ON sfu.sequencerId = ssi.id
            WHERE ss.sequencingUploadId = :sequencingUploadId
            AND ssi.Region IN ('SSU')
            GROUP BY ss.id
        )
        """
        )
        with session_scope() as session:
            results = session.execute(
                query, {"sequencingUploadId": sequencingUploadId}
            ).fetchall()

        return results

    @classmethod
    def get_missing_its_files(cls, sequencingUploadId):
        query = text(
            """
        SELECT ss.id, ss.SampleID
        FROM sequencing_samples AS ss
        WHERE ss.sequencingUploadId = :sequencingUploadId
        AND ss.id NOT IN (
            SELECT ss.id
            FROM sequencing_samples AS ss
            JOIN sequencing_sequencer_ids
                AS ssi ON ssi.sequencingSampleId = ss.id
            JOIN sequencing_files_uploaded
                AS sfu ON sfu.sequencerId = ssi.id
            WHERE ss.sequencingUploadId = :sequencingUploadId
            AND ssi.Region IN ('ITS1', 'ITS2', 'Full_ITS', 'Full_ITS_LSU')
            GROUP BY ss.id
        )
        """
        )
        with session_scope() as session:
            results = session.execute(
                query, {"sequencingUploadId": sequencingUploadId}
            ).fetchall()

        return results

    @classmethod
    def get_uploaded_files(cls, sequencingUploadId):
        # Connect to the database and create a session
        with session_scope() as session:

            # Fetch the SequencingUpload instance
            upload_instance = (
                session.query(SequencingUploadsTable)
                .filter_by(id=sequencingUploadId)
                .first()
            )

            # If no instance is found, return an empty result
            # or handle the case as needed
            if not upload_instance:
                return []

            # Access the 'bucket' and 'uploads_folder' fields
            uploads_folder = upload_instance.uploads_folder

            # Query to get all SequencingFilesUploadedTable entries
            # associated with the given sequencingUploadId
            uploaded_files = (
                session.query(
                    SequencingFilesUploadedTable,  # Select the files
                    SequencingSamplesTable.id.label(
                        "sample_id"
                    ),  # Select the corresponding sample_id
                    SequencingSequencerIDsTable.Region,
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
                .filter(
                    SequencingSamplesTable.sequencingUploadId
                    == sequencingUploadId
                )
                .all()
            )

            # Define the as_dict method within this function
            def as_dict(instance):
                """Convert SQLAlchemy model instance to a dictionary."""
                return {
                    column.name: getattr(instance, column.name)
                    for column in instance.__table__.columns
                }

            # Convert each file instance and sample_id to a dictionary
            uploaded_files_list = [
                {
                    **as_dict(file),  # File data
                    "sample_id": sample_id,  # Include the sample_id
                    "region": region,
                    "fastqc_report": check_fastqc_report(
                        file.new_name, region, uploads_folder
                    ),  # Include the fastqc_report
                }
                for file, sample_id, region in uploaded_files
            ]

            return uploaded_files_list

    @classmethod
    def get_by_user_id(cls, user_id):
        with session_scope() as session:

            # Query to get the IDs of uploads for the given user_id
            uploads = (
                session.query(SequencingUploadsTable.id)
                .filter_by(user_id=user_id)
                .all()
            )

            # Extract the upload IDs from the query results
            upload_ids = [upload.id for upload in uploads]

            return upload_ids if upload_ids else []

    @classmethod
    def list_for_transfer_picker(cls):
        """
        Lightweight list of uploads (id, project label, sample count) used
        to populate the "transfer mobile samples into a project" picker.
        """
        with session_scope() as session:
            rows = (
                session.query(
                    SequencingUploadsTable.id,
                    SequencingUploadsTable.project_id,
                    SequencingUploadsTable.uploads_folder,
                    func.count(SequencingSamplesTable.id).label("nr_samples"),
                )
                .outerjoin(
                    SequencingSamplesTable,
                    SequencingSamplesTable.sequencingUploadId
                    == SequencingUploadsTable.id,
                )
                .group_by(SequencingUploadsTable.id)
                .order_by(desc(SequencingUploadsTable.id))
                .all()
            )
            return [
                {
                    "id": r.id,
                    "project_id": r.project_id,
                    "uploads_folder": r.uploads_folder,
                    "nr_samples": r.nr_samples,
                }
                for r in rows
            ]

    @classmethod
    def delete_upload_and_files(cls, upload_id):
        with session_scope() as session:

            upload_db = (
                session.query(SequencingUploadsTable)
                .filter_by(id=upload_id)
                .first()
            )
            if not upload_db:
                logger.error(f"No upload found with id {upload_id}")
                return

            if upload_db.uploads_folder:
                uploads_directory = Path("uploads", upload_db.uploads_folder)
                extract_directory = Path(
                    "processing", upload_db.uploads_folder
                )

                try:
                    shutil.rmtree(uploads_directory)
                    logger.info(
                        "Directory '{}' and its contents "
                        "deleted successfully.".format(uploads_directory)
                    )
                except Exception as e:
                    logger.error(
                        f"Error deleting directory '{uploads_directory}': {e}"
                    )

                try:
                    shutil.rmtree(extract_directory)
                    logger.info(
                        f"Directory '{extract_directory}'"
                        f" and contents deleted."
                    )
                except Exception as e:
                    logger.error(
                        f"Error deleting directory '{extract_directory}': {e}"
                    )

            try:
                session.delete(upload_db)
                session.commit()
                logger.info(
                    f"Upload record with id {upload_id} deleted successfully."
                )
            except SQLAlchemyError as e:
                session.rollback()
                logger.error(f"Error deleting upload record: {e}")

    @classmethod
    def check_missing_sequencer_ids(cls, process_id):
        """
        Checks if any related sampleID does not have a
        sequencerID for one of its regions.
        Returns a list of sample IDs with missing sequencer IDs.
        """
        # Connect to the database and create a session
        with session_scope() as session:

            # Retrieve the SequencingUpload instance
            upload_instance = (
                session.query(SequencingUploadsTable)
                .filter_by(id=process_id)
                .first()
            )

            if not upload_instance:
                raise ValueError(
                    f"No SequencingUpload found with ID: {process_id}"
                )

            # Get the number of declared regions for this upload
            expected_regions_number = len(
                cls._get_region_primers(session, process_id)
            )

            # Query to get all samples related to the given process_id
            samples = (
                session.query(SequencingSamplesTable)
                .join(SequencingUploadsTable)
                .filter(SequencingUploadsTable.id == process_id)
                .all()
            )

            # List to store samples with missing sequencer IDs
            samples_with_missing_ids = []

            # Iterate over each sample and check the number of sequencer IDs
            for sample in samples:
                # Query to get all sequencer IDs associated with this sample
                sequencer_ids = (
                    session.query(SequencingSequencerIDsTable)
                    .filter(
                        SequencingSequencerIDsTable.sequencingSampleId
                        == sample.id
                    )
                    .all()
                )

                # Check if the number of sequencer IDs matches
                # the expected number of regions
                if len(sequencer_ids) < expected_regions_number:
                    # If not, add the sample ID to the list
                    samples_with_missing_ids.append(sample.id)

            # Return the list of sample IDs with missing sequencer IDs
            return samples_with_missing_ids

    @classmethod
    def get_samples_with_sequencers_and_files(self, sequencingUploadId):
        # Connect to the database and create a session
        with session_scope() as session:

            # Fetch the SequencingUpload instance
            upload_instance = (
                session.query(SequencingUploadsTable)
                .filter_by(id=sequencingUploadId)
                .first()
            )

            # If no instance is found, return an empty result or handle
            # the case as needed
            if not upload_instance:
                return []

            # Access the 'project' field
            uploads_folder = upload_instance.uploads_folder

            # Fetch related samples
            samples = (
                session.query(SequencingSamplesTable)
                .filter_by(sequencingUploadId=sequencingUploadId)
                .all()
            )

            # Fetch related sequencer IDs
            sequencer_ids = (
                session.query(SequencingSequencerIDsTable)
                .join(SequencingSamplesTable)
                .filter(
                    SequencingSamplesTable.sequencingUploadId
                    == sequencingUploadId
                )
                .all()
            )

            # Fetch related uploaded files
            uploaded_files = (
                session.query(
                    SequencingFilesUploadedTable,  # Select the files
                    SequencingSamplesTable.id.label(
                        "sample_id"
                    ),  # Select the corresponding sample_id
                    SequencingSequencerIDsTable.Region,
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
                .filter(
                    SequencingSamplesTable.sequencingUploadId
                    == sequencingUploadId
                )
                .all()
            )

            # Convert the fetched data to dictionaries
            def as_dict(instance):
                """Convert SQLAlchemy model instance to a dictionary."""
                return {
                    column.name: getattr(instance, column.name)
                    for column in instance.__table__.columns
                }

            samples_dict = {sample.id: as_dict(sample) for sample in samples}
            sequencer_ids_dict = {}
            for sequencer in sequencer_ids:
                sample_id = sequencer.sequencingSampleId
                if sample_id not in sequencer_ids_dict:
                    sequencer_ids_dict[sample_id] = []
                sequencer_ids_dict[sample_id].append(as_dict(sequencer))

            uploaded_files_dict = {}
            for file, sample_id, region in uploaded_files:

                # Check if the FastQC report exists
                fastqc_report = check_fastqc_report(
                    file.new_name, region, uploads_folder
                )
                if fastqc_report:
                    # Check if the total_sequences_number is updated
                    if not file.total_sequences_number:
                        SequencingFileUploaded.update_total_sequences(file.id)

                sequencer_id = file.sequencerId
                if sample_id not in uploaded_files_dict:
                    uploaded_files_dict[sample_id] = {}
                if sequencer_id not in uploaded_files_dict[sample_id]:
                    uploaded_files_dict[sample_id][sequencer_id] = []

                # Convert the file to a dictionary and
                # add the fastqc_report field
                file_dict = as_dict(file)
                file_dict["fastqc_report"] = fastqc_report

                # Append the file dictionary with the fastqc_report to the list
                uploaded_files_dict[sample_id][sequencer_id].append(file_dict)
                # Sort the list of files by 'new_name'
                uploaded_files_dict[sample_id][sequencer_id].sort(
                    key=lambda f: f["new_name"]
                )

            # Combine the data into a structured list
            result = []
            for sample_id, sample_data in samples_dict.items():
                sample_data["sequencer_ids"] = sequencer_ids_dict.get(
                    sample_id, []
                )
                for sequencer in sample_data["sequencer_ids"]:
                    sequencer_id = sequencer["id"]
                    sequencer["uploaded_files"] = uploaded_files_dict.get(
                        sample_id, {}
                    ).get(sequencer_id, [])

                result.append(sample_data)

            return result

    @classmethod
    def ensure_fastqc_reports(self, sequencingUploadId):
        # Connect to the database and create a session
        with session_scope() as session:

            # Fetch the SequencingUpload instance
            upload_instance = (
                session.query(SequencingUploadsTable)
                .filter_by(id=sequencingUploadId)
                .first()
            )

            # If no instance is found, return early
            if not upload_instance:
                return

            # Access the 'project' field
            bucket = upload_instance.project_id
            uploads_folder = upload_instance.uploads_folder

            # Fetch related uploaded files
            uploaded_files = (
                session.query(
                    SequencingFilesUploadedTable,
                    SequencingSamplesTable.id.label("sample_id"),
                    SequencingSequencerIDsTable.Region,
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
                .filter(
                    SequencingSamplesTable.sequencingUploadId
                    == sequencingUploadId
                )
                .all()
            )

            # Iterate through the files and check for FastQC reports
            for file, sample_id, region in uploaded_files:
                # Check if the FastQC report exists
                fastqc_report = check_fastqc_report(
                    file.new_name, region, uploads_folder
                )

                # If the report is missing, create it
                if not fastqc_report:
                    processed_folder = f"seq_processed/{uploads_folder}"
                    init_create_fastqc_report(
                        file.new_name, processed_folder, bucket, region
                    )

    @classmethod
    def ensure_bucket_upload_progress(self, sequencingUploadId):
        """
        Ensures that all files for a given sequencing upload have their
        bucket_upload_progress updated and initiates chunked uploads if needed.
        It also retries uploads if the file is not found in the bucket,
        even if the progress was previously marked as 100.
        """
        # Connect to the database and create a session
        with session_scope() as session:

            # Fetch the SequencingUpload instance
            upload_instance = (
                session.query(SequencingUploadsTable)
                .filter_by(id=sequencingUploadId)
                .first()
            )

            # If no instance is found, return early
            if not upload_instance:
                logger.info(
                    f"No SequencingUpload instance found for ID: {sequencingUploadId}"
                )
                return

            # Access the 'project' field
            bucket = upload_instance.project_id
            uploads_folder = upload_instance.uploads_folder

            # Fetch related uploaded files using the new helper method
            uploaded_files = self._get_uploaded_files_for_upload(
                session, sequencingUploadId
            )

            # Iterate through the files and check the bucket_upload_progress
            for file, sample_id, region in uploaded_files:
                # Construct the local path to the processed file (moved outside the if)
                processed_file_path = (
                    f"seq_processed/{uploads_folder}/{file.new_name}"
                )
                destination_upload_directory = region
                destination_blob_name = file.new_name

                # Check if upload is needed:
                # 1. If bucket_upload_progress is not set or less than 100
                # OR
                # 2. If bucket_upload_progress is 100, but the file is NOT found in the bucket
                if (
                    not file.bucket_upload_progress
                    or file.bucket_upload_progress < 100
                    or not check_file_exists_in_bucket(
                        local_file_path=processed_file_path,
                        destination_upload_directory=destination_upload_directory,
                        destination_blob_name=destination_blob_name,
                        bucket_name=bucket,
                    )
                ):
                    # Calculate MD5 if it is null
                    if not file.md5:
                        file.md5 = calculate_md5(
                            processed_file_path
                        )  # Calculate MD5
                        # Update the md5 field in the database
                        session.commit()  # Commit the change to the database

                    # Start the chunked upload to the bucket
                    init_bucket_chunked_upload_v2(
                        local_file_path=processed_file_path,
                        destination_upload_directory=destination_upload_directory,
                        destination_blob_name=destination_blob_name,
                        sequencer_file_id=file.id,
                        bucket_name=bucket,
                        known_md5=file.md5,  # Pass the calculated MD5
                    )
            logger.info(
                f"Finished ensuring bucket upload progress for SequencingUpload ID: {sequencingUploadId}"
            )

    @classmethod
    def update_field(cls, id, fieldname, value):
        with session_scope() as session:

            # Fetch the existing record
            upload_db = (
                session.query(SequencingUploadsTable).filter_by(id=id).first()
            )

            if not upload_db:
                return None

            # Update the specified field
            setattr(upload_db, fieldname, value)

            # Commit the changes
            session.commit()

            return True

    @classmethod
    def sanitize_mapping_string(cls, value):
        """Sanitizes strings for Lotus3 mapping files (replaces spaces with underscores, etc.)."""
        if value is None:
            return "NA"
        # First, transliterate Unicode characters to ASCII equivalents
        transliterated = unidecode(str(value))
        sanitized = re.sub(r"\s+", "_", transliterated.strip())
        # Now, remove any remaining non-word, non-hyphen, non-underscore ASCII characters
        sanitized = re.sub(r"[^\w\-_]", "", sanitized)
        return sanitized

    @classmethod
    def generate_mapping_files_for_process(cls, process_id, mode):
        """Wrapper for single-project mapping file generation."""
        samples_data_complete = cls.get_samples_with_sequencers_and_files(
            process_id
        )
        process_data = cls.get(process_id)

        # Inject project-level metadata into sample data for the generator
        for sample in samples_data_complete:
            sample["project_country"] = process_data.get("Country")

        # Build the region/primer dictionary specific to this process
        region_dict = {}
        for entry in process_data.get("region_primers", []):
            seqs = get_sequences_based_on_primers(
                entry.get("forward_primer"),
                entry.get("reverse_primer"),
            )
            if seqs:
                region_dict[seqs["Region"]] = {
                    "Forward Primer": seqs["Forward Primer"],
                    "Reverse Primer": seqs["Reverse Primer"],
                }

        output_dir = (
            f"seq_processed/{process_data['uploads_folder']}/mapping_files/"
        )
        bucket = process_data["project_id"]

        return cls.generate_mapping_files_from_data(
            samples_data_complete, output_dir, bucket, region_dict, mode
        )

    @classmethod
    def generate_mapping_files_from_data(
        cls, samples_data_complete, output_dir, bucket, region_dict, mode
    ):
        """Core logic to generate mapping files from any aggregated sample dataset."""
        region_data = defaultdict(list)
        sample_info = {}

        # Process each sample data
        for sample_data in samples_data_complete:
            sample_id = sample_data["SampleID"]

            if sample_id not in sample_info:
                sample_info[sample_id] = {
                    "site_name": cls.sanitize_mapping_string(
                        sample_data["Site_name"]
                    ),
                    "latitude": sample_data["Latitude"],
                    "longitude": sample_data["Longitude"],
                    "vegetation": cls.sanitize_mapping_string(
                        sample_data["Vegetation"]
                    ),
                    "land_use": cls.sanitize_mapping_string(
                        sample_data["Land_use"]
                    ),
                    "ecosystem": cls.sanitize_mapping_string(
                        sample_data["Ecosystem"]
                    ),
                    "sample_or_control": sample_data["Sample_or_Control"],
                    "project_country": cls.sanitize_mapping_string(
                        sample_data.get("project_country")
                    ),
                    "project_uploads_folder": sample_data.get(
                        "project_uploads_folder"
                    ),
                    "files_by_run": defaultdict(
                        lambda: defaultdict(list)
                    ),  # Structure: [region][run_id] = [files]
                }

            if "sequencer_ids" in sample_data:
                for sequencer in sample_data["sequencer_ids"]:
                    region = sequencer["Region"]
                    # Use the actual sequencing_run name, defaulting to Run_1
                    sequencing_run = sequencer.get("sequencing_run") or "Run_1"

                    if "uploaded_files" in sequencer:
                        paired_files = [
                            f["new_name"]
                            for f in sequencer["uploaded_files"]
                            if not f.get("exclude_from_mapping", False)
                        ]
                        paired_files = sorted(paired_files)

                        if mode == "only_forward" and paired_files:
                            sample_info[sample_id]["files_by_run"][region][
                                sequencing_run
                            ].append(paired_files[0])
                        elif len(paired_files) == 2:
                            sample_info[sample_id]["files_by_run"][region][
                                sequencing_run
                            ].extend(paired_files)

        # Refuse to generate mapping files that LotuS3 would reject (or
        # silently mishandle) -- better to stop here than produce a mapping
        # file that fails partway through a run.
        invalid_sample_ids = find_invalid_lotus_sample_ids(sample_info.keys())
        if invalid_sample_ids:
            details = "; ".join(
                f"{p['sample_id']!r}: {', '.join(p['issues'])}"
                for p in invalid_sample_ids
            )
            raise ValueError(
                "Mapping file generation aborted -- the following "
                f"SampleIDs are not valid for LotuS3: {details}"
            )

        # Write files for each region
        os.makedirs(output_dir, exist_ok=True)
        for sample_id, info in sample_info.items():
            sample_or_control = (
                "sample"
                if info["sample_or_control"] in ["True sample", "True Sample"]
                else info["sample_or_control"]
            )

            for region, runs in info["files_by_run"].items():
                # Now we iterate through each run for this region
                for run_id, files in runs.items():
                    resolved_files = []
                    folder_name = info.get("project_uploads_folder")

                    for f in sorted(files):
                        if folder_name:
                            abs_path = os.path.join(
                                "/", "seq_processed", folder_name, f
                            )
                            resolved_files.append(abs_path)
                        else:
                            resolved_files.append(f)

                    fastq_files_combined = ",".join(resolved_files)

                    row = [
                        sample_id,
                        fastq_files_combined,
                        region_dict[region]["Forward Primer"],
                        region_dict[region]["Reverse Primer"],
                        info["site_name"],
                        (
                            info["latitude"]
                            if sample_or_control != "Control"
                            else ""
                        ),
                        (
                            info["longitude"]
                            if sample_or_control != "Control"
                            else ""
                        ),
                        (
                            info["project_country"]
                            if sample_or_control != "Control"
                            else ""
                        ),
                        (
                            info["vegetation"]
                            if sample_or_control != "Control"
                            else ""
                        ),
                        (
                            info["land_use"]
                            if sample_or_control != "Control"
                            else ""
                        ),
                        (
                            info["ecosystem"]
                            if sample_or_control != "Control"
                            else ""
                        ),
                        sample_or_control,
                        run_id,  # FIXED: Using the actual run_id instead of hardcoded "Run_1"
                    ]
                    region_data[region].append(row)

        # Write TSVs and upload to bucket
        for region, rows in region_data.items():
            mapping_filename = f"{region}_Mapping.txt"
            output_file_path = os.path.join(output_dir, mapping_filename)
            with open(output_file_path, "w", newline="") as file:
                writer = csv.writer(file, delimiter="\t")
                writer.writerow(
                    [
                        "#SampleID",
                        "fastqFile",
                        "ForwardPrimer",
                        "ReversePrimer",
                        "Site_name",
                        "Latitude",
                        "Longitude",
                        "Country",
                        "Vegetation",
                        "Land_use",
                        "Ecosystem",
                        "Sample_or_Control",
                        "SequencingRun",
                    ]
                )
                writer.writerows(rows)

            init_bucket_chunked_upload_v2(
                local_file_path=output_file_path,
                destination_upload_directory=None,
                destination_blob_name=mapping_filename,
                sequencer_file_id=None,
                bucket_name=bucket,
                known_md5=None,
            )
        return []

    @classmethod
    def export_sample_locations(cls, process_id):
        # Fetch sample data for the process ID
        samples_data_complete = cls.get_samples_with_sequencers_and_files(
            process_id
        )

        # Extract only the required fields: sample_id, latitude, longitude
        sample_locations = [
            {
                "sample_id": sample_data["SampleID"],
                "latitude": sample_data.get("Latitude", "NA"),
                "longitude": sample_data.get("Longitude", "NA"),
            }
            for sample_data in samples_data_complete
        ]

        # Create output directory if it doesn't exist
        process_data = cls.get(process_id)
        uploads_folder = process_data["uploads_folder"]
        output_dir = f"seq_processed/{uploads_folder}/metadata/"
        os.makedirs(output_dir, exist_ok=True)

        # Define the output CSV file path
        output_file_path = os.path.join(output_dir, "sample_locations.csv")

        # Write the data to the CSV file
        with open(output_file_path, "w", newline="") as csvfile:
            fieldnames = ["sample_id", "latitude", "longitude"]
            writer = csv.DictWriter(csvfile, fieldnames=fieldnames)

            # Write the header row
            writer.writeheader()

            # Write the sample location data
            writer.writerows(sample_locations)

        # Return the path of the generated file
        return output_file_path

    @classmethod
    def check_mapping_files_exist(self, process_id):
        process_data = self.get(process_id)
        uploads_folder = process_data["uploads_folder"]
        mappings_folder = os.path.join(
            "seq_processed", uploads_folder, "mapping_files"
        )
        existing_mappings = []

        if process_data["regions"]:
            for region in process_data["regions"]:
                mapping_file = os.path.join(
                    mappings_folder, f"{region}_Mapping.txt"
                )
                if os.path.isfile(mapping_file):
                    existing_mappings.append(region)
            return existing_mappings
        else:
            return []

    @classmethod
    def check_lotus2_reports_exist(cls, process_id):
        with session_scope() as session:
            process_data = cls.get(process_id)

            # Extract uploads folder and bucket from process data
            uploads_folder = process_data["uploads_folder"]
            bucket = process_data["project_id"]
            results = []  # To store the results for each region

            # Iterate through each region
            for index, region in enumerate(process_data["regions"]):
                # Query to get all analysis types for the specified region

                analysis_types = (
                    session.query(SequencingAnalysisTypesTable)
                    .filter(SequencingAnalysisTypesTable.region == region)
                    .all()  # Retrieve all matching rows as a list
                )

                # Example of iterating over the result
                for analysis_type in analysis_types:
                    analysis_type_name = analysis_type.name
                    region_result = {
                        "region": region,
                        "report_status": None,
                        "log_files_exist": {
                            "LotuS_progout": False,
                            "demulti": False,
                            "LotuS_run": False,
                            "phyloseq": False,
                            "lotus2_command_outcome": False,
                        },
                        "bucket_log_exists": False,
                        "lotus2_command_outcome": False,
                        "read_stats": None,
                        "analysis_type": analysis_type_name,
                        "analysis_type_id": analysis_type.id,
                        "parameters": {},
                        "started_at": None,
                        "finished_at": None,
                    }
                    analysis_id = SequencingAnalysis.get_by_upload_and_type(
                        process_id, analysis_type.id
                    )
                    if analysis_id:
                        analysis = SequencingAnalysis.get(analysis_id)
                        region_result["lotus2_status"] = analysis.lotus2_status
                        region_result["parameters"] = analysis.parameters
                        region_result["lotus2_command_outcome"] = (
                            analysis.lotus2_result
                        )
                        region_result["read_stats"] = parse_lotus2_read_stats(
                            analysis.lotus2_result
                        )
                        region_result["started_at"] = (
                            analysis.lotus2_started_at
                        )
                        region_result["finished_at"] = (
                            analysis.lotus2_finished_at
                        )

                        # Proceed only if the status is "Finished"
                        if region_result["lotus2_status"] == "Finished":

                            # Construct the path to the log
                            # files inside uploads_folder
                            report_folder = os.path.join(
                                "seq_processed",
                                uploads_folder,
                                "lotus2_report",
                                analysis_type.name,
                            )

                            log_folder = os.path.join(
                                report_folder,
                                "LotuSLogS",
                            )

                            # Check if the required log files exist locally
                            lotus_progout_file = os.path.join(
                                log_folder, "LotuS_progout.log"
                            )
                            demulti_file = os.path.join(
                                log_folder, "demulti.log"
                            )
                            lotus_run_file = os.path.join(
                                log_folder, "LotuS_run.log"
                            )
                            phyloseq_file = os.path.join(
                                report_folder, "phyloseq.Rdata"
                            )
                            # Update the existence status in the
                            # result dictionary
                            region_result["log_files_exist"][
                                "LotuS_progout"
                            ] = os.path.isfile(lotus_progout_file)
                            region_result["log_files_exist"]["demulti"] = (
                                os.path.isfile(demulti_file)
                            )
                            region_result["log_files_exist"]["LotuS_run"] = (
                                os.path.isfile(lotus_run_file)
                            )
                            region_result["log_files_exist"]["phyloseq"] = (
                                os.path.isfile(phyloseq_file)
                            )
                            region_result["log_files_exist"][
                                "lotus2_command_outcome"
                            ] = bool(analysis.lotus2_result)
                            # Check if we need to verify files in the bucket
                            bucket_directory = (
                                f"lotus2_report/"
                                f"{analysis_type.name}/LotuSLogS"
                            )
                            # Check if LotuS_progout.log exists in the bucket
                            progout_exists = check_file_exists_in_bucket(
                                local_file_path=lotus_progout_file,
                                destination_upload_directory=bucket_directory,
                                destination_blob_name="LotuS_progout.log",
                                bucket_name=bucket,
                            )
                            region_result["bucket_log_exists"] = progout_exists

                    # Append the region result to the results list
                    results.append(region_result)
            return results

    @classmethod
    def check_all_files_uploaded(cls, sequencingUploadId):
        """
        Checks if all files associated with a SequencingUpload instance
        have been successfully uploaded to the Google Cloud Storage bucket.

        Args:
            sequencingUploadId (int): The ID of the SequencingUpload instance.

        Returns:
            bool: True if all files are found in the bucket, False otherwise.
        """
        from google.cloud import storage

        with session_scope() as session:
            upload_instance = (
                session.query(SequencingUploadsTable)
                .filter_by(id=sequencingUploadId)
                .first()
            )

            if not upload_instance:
                logger.info(
                    f"No SequencingUpload instance found for ID: {sequencingUploadId}. Returning False."
                )
                return False

            bucket_name = upload_instance.project_id

            uploaded_files = cls._get_uploaded_files_for_upload(
                session, sequencingUploadId
            )

            if not uploaded_files:
                logger.info(
                    f"No files found for SequencingUpload ID: {sequencingUploadId}. Returning True."
                )
                return True

            # Group files by region to avoid redundant listings
            files_by_region = {}
            for file, sample_id, region in uploaded_files:
                files_by_region.setdefault(region, []).append(file.new_name)

            # Initialize client once
            storage_client = storage.Client()

            # For each region, list all blobs and check
            for region, expected_files in files_by_region.items():
                prefix = f"{region}/"  # GCS "folder"
                try:
                    bucket = storage_client.bucket(bucket_name)
                    blobs = list(bucket.list_blobs(prefix=prefix))
                    blob_names = {blob.name.split("/")[-1] for blob in blobs}

                    for filename in expected_files:
                        if filename not in blob_names:
                            logger.info(
                                f"File '{filename}' not found in bucket '{bucket_name}' under directory '{region}'. Returning False."
                            )
                            return False
                except Exception as e:
                    logger.exception(f"Error while accessing GCS bucket: {e}")
                    return False

            logger.info(
                f"All files for SequencingUpload ID: {sequencingUploadId} found in bucket. Returning True."
            )
            return True

    @classmethod
    def delete_local_files(cls, sequencingUploadId):
        """
        Deletes local files associated with a SequencingUpload instance
        after ensuring they have been uploaded to the Google Cloud Storage bucket.

        Args:
            sequencingUploadId (int): The ID of the SequencingUpload instance.

        Returns:
            bool: True if all local files were successfully deleted, False otherwise.
        """
        # First, ensure all files are uploaded to the bucket
        if not cls.check_all_files_uploaded(sequencingUploadId):
            logger.info(
                f"Not all files for SequencingUpload ID: {sequencingUploadId} are uploaded to the bucket. Aborting local file deletion."
            )
            return False

        with session_scope() as session:
            # Fetch the SequencingUpload instance to get necessary paths
            upload_instance = (
                session.query(SequencingUploadsTable)
                .filter_by(id=sequencingUploadId)
                .first()
            )

            if not upload_instance:
                logger.info(
                    f"No SequencingUpload instance found for ID: {sequencingUploadId}. Cannot delete local files."
                )
                return False

            uploads_folder = upload_instance.uploads_folder

            # Fetch related uploaded files using the new helper method
            uploaded_files = cls._get_uploaded_files_for_upload(
                session, sequencingUploadId
            )

            if not uploaded_files:
                logger.info(
                    f"No files found for SequencingUpload ID: {sequencingUploadId}. No local files to delete."
                )
                return True  # No files to delete, so consider it successful

            all_deleted_successfully = True
            for file, sample_id, region in uploaded_files:
                local_file_path = (
                    f"seq_processed/{uploads_folder}/{file.new_name}"
                )

                if os.path.exists(local_file_path):
                    try:
                        os.remove(local_file_path)
                        logger.info(
                            f"Successfully deleted local file: {local_file_path}"
                        )
                    except OSError as e:
                        logger.error(
                            f"Error deleting local file {local_file_path}: {e}"
                        )
                        all_deleted_successfully = False
                else:
                    logger.info(
                        f"Local file not found (already deleted or never existed): {local_file_path}"
                    )

            return all_deleted_successfully

    @classmethod
    def check_rscripts_reports_exist(cls, process_id):
        with session_scope() as session:
            process_data = cls.get(process_id)

            # Extract uploads folder and bucket from process data
            uploads_folder = process_data["uploads_folder"]
            bucket = process_data["project_id"]
            results = []  # To store the results for each region

            # Iterate through each region
            for index, region in enumerate(process_data["regions"]):
                # Query to get all analysis types for the specified region

                analysis_types = (
                    session.query(SequencingAnalysisTypesTable)
                    .filter(SequencingAnalysisTypesTable.region == region)
                    .all()  # Retrieve all matching rows as a list
                )

                # Example of iterating over the result
                for analysis_type in analysis_types:
                    analysis_type_name = analysis_type.name
                    region_result = {
                        "region": region,
                        "report_status": None,
                        "files_exist": {
                            "LibrarySize": False,
                            "control_vs_sample": False,
                            "filtered_rarefaction": False,
                            "physeq_decontam": False,
                            "metadata_chaorichness": False,
                            "contaminants": False,
                            "physeq_by_genus": False,
                            "physeq_by_genus_png": False,
                            "rscripts_command_outcome": False,
                            "vtx_table": False,
                        },
                        "bucket_log_exists": False,
                        "rscripts_command_outcome": False,
                        "analysis_type": analysis_type_name,
                        "analysis_type_id": analysis_type.id,
                        "lotus2_command": None,
                        "lotus2_result": None,
                        "started_at": None,
                        "finished_at": None,
                    }
                    analysis_id = SequencingAnalysis.get_by_upload_and_type(
                        process_id, analysis_type.id
                    )
                    if analysis_id:
                        analysis = SequencingAnalysis.get(analysis_id)
                        region_result["rscripts_status"] = (
                            analysis.rscripts_status
                        )
                        region_result["started_at"] = (
                            analysis.rscripts_started_at
                        )
                        region_result["finished_at"] = (
                            analysis.rscripts_finished_at
                        )
                        region_result["files_exist"][
                            "rscripts_command_outcome"
                        ] = bool(analysis.rscripts_result)
                        region_result["rscripts_command_outcome"] = (
                            analysis.rscripts_result
                        )
                        region_result["lotus2_command"] = (
                            analysis.lotus2_command
                        )
                        region_result["lotus2_result"] = analysis.lotus2_result
                        region_result["id"] = analysis_id
                        # Proceed only if the status is "Finished"
                        if region_result["rscripts_status"] == "Finished":

                            # Construct the path to the log files
                            # inside uploads_folder
                            report_folder = os.path.join(
                                "seq_processed",
                                uploads_folder,
                                "r_output",
                                analysis_type.name,
                            )

                            # Check if the required log files exist locally
                            library_size_file = os.path.join(
                                report_folder, "LibrarySize.pdf"
                            )
                            region_result["files_exist"]["LibrarySize"] = (
                                os.path.isfile(library_size_file)
                            )

                            control_vs_sample_file = os.path.join(
                                report_folder, "control_vs_sample.pdf"
                            )
                            region_result["files_exist"][
                                "control_vs_sample"
                            ] = os.path.isfile(control_vs_sample_file)

                            filtered_rarefaction_file = os.path.join(
                                report_folder, "filtered_rarefaction.pdf"
                            )
                            region_result["files_exist"][
                                "filtered_rarefaction"
                            ] = os.path.isfile(filtered_rarefaction_file)

                            physeq_decontam_file = os.path.join(
                                report_folder, "physeq_decontam.Rdata"
                            )
                            region_result["files_exist"]["physeq_decontam"] = (
                                os.path.isfile(physeq_decontam_file)
                            )

                            metadata_chaorichness_file = os.path.join(
                                report_folder, "metadata_chaorichness.csv"
                            )
                            region_result["files_exist"][
                                "metadata_chaorichness"
                            ] = os.path.isfile(metadata_chaorichness_file)

                            contaminants_file = os.path.join(
                                report_folder, "contaminants.csv"
                            )
                            region_result["files_exist"]["contaminants"] = (
                                os.path.isfile(contaminants_file)
                            )

                            physeq_by_genus_file = os.path.join(
                                report_folder, "ecm_physeq_by_genus.pdf"
                            )

                            if analysis_type.name in [
                                "SSU_dada2",
                                "SSU_vsearch",
                                "SSU_eukaryome",
                            ]:
                                physeq_by_genus_file = os.path.join(
                                    report_folder, "amf_physeq_by_genus.pdf"
                                )

                                vtx_table_file = os.path.join(
                                    report_folder,
                                    "SSU_dada2_ASV_VTX_tophit_pident97_qcov98.tsv",
                                )
                                region_result["files_exist"]["vtx_table"] = (
                                    os.path.isfile(vtx_table_file)
                                )
                            region_result["files_exist"]["physeq_by_genus"] = (
                                os.path.isfile(physeq_by_genus_file)
                            )
                            physeq_by_genus_png_file = (
                                os.path.splitext(physeq_by_genus_file)[0]
                                + ".png"
                            )
                            region_result["files_exist"][
                                "physeq_by_genus_png"
                            ] = os.path.isfile(physeq_by_genus_png_file)

                            # Check if we need to verify files in the bucket
                            bucket_directory = (
                                f"lotus2_report/"
                                f"{analysis_type.name}/r_scripts_output"
                            )
                            # Check if LotuS_progout.log exists in the bucket
                            decontam_exists = check_file_exists_in_bucket(
                                local_file_path=physeq_decontam_file,
                                destination_upload_directory=bucket_directory,
                                destination_blob_name="physeq_decontam.Rdata",
                                bucket_name=bucket,
                            )
                            region_result["bucket_log_exists"] = (
                                decontam_exists
                            )

                    # Append the region result to the results list
                    results.append(region_result)
            return results

    @classmethod
    def download_files_from_bucket(cls, sequencingUploadId):
        """
        Initiates asynchronous downloads of files from the Google Cloud Storage bucket
        to the local folder if they exist in the bucket but not locally.

        Args:
            sequencingUploadId (int): The ID of the SequencingUpload instance.

        Returns:
            bool: True if all necessary download tasks were successfully initiated, False otherwise.
        """
        with session_scope() as session:
            # Fetch the SequencingUpload instance
            upload_instance = (
                session.query(SequencingUploadsTable)
                .filter_by(id=sequencingUploadId)
                .first()
            )

            if not upload_instance:
                logger.info(
                    f"No SequencingUpload instance found for ID: {sequencingUploadId}. Cannot initiate file downloads."
                )
                return False

            bucket_name = upload_instance.project_id
            uploads_folder = upload_instance.uploads_folder

            # Fetch related uploaded files
            uploaded_files = cls._get_uploaded_files_for_upload(
                session, sequencingUploadId
            )

            if not uploaded_files:
                logger.info(
                    f"No files found for SequencingUpload ID: {sequencingUploadId}. No files to download."
                )
                return True  # No files to download, consider it successful

            all_tasks_initiated_successfully = True
            for file, sample_id, region in uploaded_files:
                local_file_path = (
                    f"seq_processed/{uploads_folder}/{file.new_name}"
                )
                destination_upload_directory = (
                    region  # The region acts as a directory in the bucket
                )
                destination_blob_name = file.new_name
                blob_path = os.path.join(
                    destination_upload_directory, destination_blob_name
                )

                # Check if file exists in bucket AND does NOT exist locally
                file_exists_in_bucket = check_file_exists_in_bucket(
                    local_file_path=local_file_path,
                    destination_upload_directory=destination_upload_directory,
                    destination_blob_name=destination_blob_name,
                    bucket_name=bucket_name,
                )
                file_exists_locally = os.path.exists(local_file_path)

                if file_exists_in_bucket and not file_exists_locally:
                    logger.info(
                        f"File '{file.new_name}' (ID: {file.id}) found in bucket but not locally. Attempting to initiate download task..."
                    )
                    # Call the new helper function to initiate the download task
                    task_initiated = init_download_file_from_bucket(
                        bucket_name=bucket_name,
                        blob_path=blob_path,
                        local_file_path=local_file_path,
                    )
                    if not task_initiated:
                        all_tasks_initiated_successfully = False
                elif not file_exists_in_bucket:
                    logger.warning(
                        f"File '{file.new_name}' (ID: {file.id}) not found in bucket '{bucket_name}' under directory '{region}'. Cannot initiate download."
                    )
                    all_tasks_initiated_successfully = False  # Consider it a failure if a file that should be downloaded isn't in the bucket
                else:
                    logger.info(
                        f"File '{file.new_name}' (ID: {file.id}) already exists locally at '{local_file_path}'. Skipping download initiation."
                    )

            return all_tasks_initiated_successfully

    @classmethod
    def adapters_count(cls, id):
        from models.sequencing_sequencer_ids import SequencingSequencerId

        sequencer_ids = cls.get_sequencer_ids(id)
        process_data = cls.get(id)
        # logger.info(process_data)

        primers_dictionary = build_region_primer_dict(process_data)
        for sequencer_id in sequencer_ids:
            region = sequencer_id["Region"]
            # pass the sequencer_id, the region,
            # the forward and reverse primers
            SequencingSequencerId.adapters_count(
                sequencer_id,
                process_folder=process_data["uploads_folder"],
                forward_primer=primers_dictionary[region]["Forward Primer"],
                reverse_primer=primers_dictionary[region]["Reverse Primer"],
                reverse_primer_revcomp=primers_dictionary[region][
                    "Reverse Primer Revcomp"
                ],
            )

    @classmethod
    def process_otu_data(
        cls, csv_file_path, sequencing_upload_id, analysis_id
    ):
        # Step 1: Read CSV into a Pandas DataFrame
        df = pd.read_csv(csv_file_path)
        # Step 2: Get all existing samples upfront
        samples = cls.get_samples(
            sequencing_upload_id
        )  # Fetch all samples once
        samples_dict = {
            sample["SampleID"]: sample["id"] for sample in samples
        }  # Map SampleID -> id
        # logger.info(samples_dict)

        # Part A: Create taxonomies and return their IDs
        taxonomies = cls.create_taxonomies_from_csv(
            df, sequencing_upload_id, samples_dict
        )

        # Part B: Bulk create OTUs using the taxonomy_ids
        with session_scope() as session:
            otus = []
            counter = 0

            for sample_id, taxonomy_id, abundance, ecm_flag in taxonomies:
                # Ensure that all required values are present and not None
                if (
                    sample_id is not None
                    and pd.notna(taxonomy_id)
                    and abundance is not None
                    and analysis_id is not None
                ):
                    counter += 1
                    otu = OTU(
                        sample_id=sample_id,
                        taxonomy_id=taxonomy_id,
                        abundance=abundance,
                        sequencing_analysis_id=analysis_id,
                        ecm_flag=ecm_flag,
                    )
                    otus.append(otu)

            # Bulk insert OTUs into the database
            if otus:
                session.add_all(otus)
                session.commit()

        logger.info(f"Nr of OTUs we found: {counter}")
        logger.info("OTU data processed and stored successfully.")

    @classmethod
    def create_taxonomies_from_csv(
        cls, df, sequencing_upload_id, samples_dict
    ):
        df = df.copy()
        # Drop rows where Domain is missing (optional,
        #  prevents unnecessary processing)
        df = df[df["Domain"].notna() & (df["Domain"] != "")]

        # Extract unique taxonomies
        unique_taxonomies = df[
            [
                "Domain",
                "Phylum",
                "Class",
                "Order",
                "Family",
                "Genus",
                "Species",
            ]
        ].drop_duplicates()

        logger.info(f"Found {len(unique_taxonomies)} unique taxonomies.")

        taxonomy_id_map = {}  # Maps taxonomy tuples to their database IDs

        # Start a session for database interaction
        with session_scope() as session:
            for _, row in unique_taxonomies.iterrows():
                # Create the taxonomy and store its ID in the map
                taxonomy_id = TaxonomyManager.create(
                    domain_name=row["Domain"],
                    phylum_name=row["Phylum"],
                    class_name=row["Class"],
                    order_name=row["Order"],
                    family_name=row["Family"],
                    genus_name=row["Genus"],
                    species_name=row["Species"],
                    session=session,
                )
                taxonomy_tuple = tuple(
                    row
                )  # Convert row to a tuple for unique identification
                taxonomy_id_map[taxonomy_tuple] = taxonomy_id  # Store in map

        # Map sample IDs to taxonomy IDs
        df["taxonomy_tuple"] = df[
            [
                "Domain",
                "Phylum",
                "Class",
                "Order",
                "Family",
                "Genus",
                "Species",
            ]
        ].apply(
            tuple, axis=1
        )  # Convert taxonomy columns into a tuple

        df["taxonomy_id"] = df["taxonomy_tuple"].map(
            taxonomy_id_map
        )  # Map to taxonomy_id

        # Create a list of tuples with (sample_id, taxonomy_id, abundance)
        # Use samples_dict to map SampleID to id and ensure we pass
        # the abundance as well
        taxonomies = []
        for _, row in df.iterrows():
            sample = str(row["sample_id"])
            sample_id = samples_dict.get(
                sample
            )  # Get the sample ID from the dict

            if not sample_id and sample.startswith(
                "S_"
            ):  # Only try without "S_" if the sample starts with it
                sample_without_prefix = sample[2:]  # Remove the "S_" prefix
                sample_id = samples_dict.get(sample_without_prefix)

            if (
                sample_id
            ):  # Only proceed if the sample exists in the dictionary
                ecm_flag = row["ecm_flag"] if "ecm_flag" in df.columns else 0
                taxonomies.append(
                    (sample_id, row["taxonomy_id"], row["abundance"], ecm_flag)
                )

        logger.info(f"Mapped taxonomies to sample IDs: {len(taxonomies)}")

        return taxonomies

    @classmethod
    def create_symlinks(cls, sequencingUploadId):
        process_data = cls.get(sequencingUploadId)
        uploads_folder = process_data["uploads_folder"]
        upload_files = cls.get_uploaded_files(sequencingUploadId)

        base_path = os.path.join("seq_processed", uploads_folder)
        share_folder = os.path.join(base_path, "share")
        r_output_folder = "r_output"
        fastqc_folder = "fastqc"
        lotus2_report_folder = "lotus2_report"

        # Ensure 'share' folder exists
        os.makedirs(share_folder, exist_ok=True)

        # Create relative symlink for report.pdf
        report_source = os.path.join(r_output_folder, "report.pdf")
        report_target = os.path.join("..", r_output_folder, "report.pdf")
        report_symlink = os.path.join(share_folder, "report.pdf")
        if os.path.exists(
            os.path.join(base_path, report_source)
        ) and not os.path.islink(report_symlink):
            os.symlink(report_target, report_symlink)

        for region in process_data["regions"]:
            region_folder = os.path.join(share_folder, region)
            raw_folder = os.path.join(region_folder, "raw")
            results_folder = os.path.join(region_folder, "results")
            report_images_folder = os.path.join(
                results_folder, "report_images"
            )
            predecontam_folder = os.path.join(results_folder, "predecontam")

            # Ensure directories exist
            os.makedirs(raw_folder, exist_ok=True)
            os.makedirs(results_folder, exist_ok=True)
            os.makedirs(predecontam_folder, exist_ok=True)
            os.makedirs(report_images_folder, exist_ok=True)

            # Create relative symlinks for raw files
            for file in upload_files:
                if file["region"] == region:
                    # Correct the relative path to go up three levels
                    target_path = os.path.join(
                        "..", "..", "..", file["new_name"]
                    )
                    symlink_path = os.path.join(raw_folder, file["new_name"])
                    source_file = os.path.join(base_path, file["new_name"])

                    if os.path.exists(source_file) and not os.path.islink(
                        symlink_path
                    ):
                        os.symlink(target_path, symlink_path)

            # Determine the correct folder name for SSU/SSUFre
            if region == "SSU":
                region_path = "SSU_dada2"
            elif region == "SSUFre":
                region_path = "SSUFre_dada2"
            else:
                region_path = region
            base_lotus_path = os.path.join(
                base_path, lotus2_report_folder, region_path
            )
            base_r_output_path = os.path.join(
                base_path, r_output_folder, region_path
            )

            relative_lotus2_path_three_back = os.path.join(
                "..", "..", "..", lotus2_report_folder, region_path
            )
            relative_lotus2_path_four_back = os.path.join(
                "..", relative_lotus2_path_three_back
            )
            relative_r_output_path_three_back = os.path.join(
                "..", "..", "..", r_output_folder, region_path
            )
            relative_r_output_path_four_back = os.path.join(
                "..", "..", "..", "..", r_output_folder, region_path
            )

            # Define all file mappings in a structured dictionary
            file_mappings = {
                "contaminants.csv": {
                    "source": os.path.join(
                        base_r_output_path, "contaminants.csv"
                    ),
                    "symlink": os.path.join(
                        relative_r_output_path_three_back, "contaminants.csv"
                    ),
                },
                "multiqc_report.html": {
                    "source": os.path.join(
                        base_path, fastqc_folder, region, "multiqc_report.html"
                    ),
                    "symlink": os.path.join(
                        "..",
                        "..",
                        "..",
                        fastqc_folder,
                        region,
                        "multiqc_report.html",
                    ),
                },
                "physeq_decontam.Rdata": {
                    "source": os.path.join(
                        base_r_output_path, "physeq_decontam.Rdata"
                    ),
                    "symlink": os.path.join(
                        relative_r_output_path_three_back,
                        "physeq_decontam.Rdata",
                    ),
                },
                "predecontam/phyloseq_predecontam.Rdata": {
                    "source": os.path.join(base_lotus_path, "phyloseq.Rdata"),
                    "symlink": os.path.join(
                        relative_lotus2_path_four_back, "phyloseq.Rdata"
                    ),
                },
                "report_images/control_vs_sample.pdf": {
                    "source": os.path.join(
                        base_r_output_path, "control_vs_sample.pdf"
                    ),
                    "symlink": os.path.join(
                        relative_r_output_path_four_back,
                        "control_vs_sample.pdf",
                    ),
                },
                "report_images/filtered_rarefaction.pdf": {
                    "source": os.path.join(
                        base_r_output_path, "filtered_rarefaction.pdf"
                    ),
                    "symlink": os.path.join(
                        relative_r_output_path_four_back,
                        "filtered_rarefaction.pdf",
                    ),
                },
                "report_images/LibrarySize.pdf": {
                    "source": os.path.join(
                        base_r_output_path, "LibrarySize.pdf"
                    ),
                    "symlink": os.path.join(
                        relative_r_output_path_four_back, "LibrarySize.pdf"
                    ),
                },
                "ExtraFiles": {
                    "source": os.path.join(base_lotus_path, "ExtraFiles"),
                    "symlink": os.path.join(
                        relative_lotus2_path_three_back, "ExtraFiles"
                    ),
                },
                "hiera_BLAST.txt": {
                    "source": os.path.join(base_lotus_path, "hiera_BLAST.txt"),
                    "symlink": os.path.join(
                        relative_lotus2_path_three_back, "hiera_BLAST.txt"
                    ),
                },
                "higherLvl": {
                    "source": os.path.join(base_lotus_path, "higherLvl"),
                    "symlink": os.path.join(
                        relative_lotus2_path_three_back, "higherLvl"
                    ),
                },
                "LotuSLogS": {
                    "source": os.path.join(base_lotus_path, "LotuSLogS"),
                    "symlink": os.path.join(
                        relative_lotus2_path_three_back, "LotuSLogS"
                    ),
                },
                "OTU.biom": {
                    "source": os.path.join(base_lotus_path, "OTU.biom"),
                    "symlink": os.path.join(
                        relative_lotus2_path_three_back, "OTU.biom"
                    ),
                },
                "OTU.fna": {
                    "source": os.path.join(base_lotus_path, "OTU.fna"),
                    "symlink": os.path.join(
                        relative_lotus2_path_three_back, "OTU.fna"
                    ),
                },
                "OTUphylo.nwk": {
                    "source": os.path.join(base_lotus_path, "OTUphylo.nwk"),
                    "symlink": os.path.join(
                        relative_lotus2_path_three_back, "OTUphylo.nwk"
                    ),
                },
                "OTU.txt": {
                    "source": os.path.join(base_lotus_path, "OTU.txt"),
                    "symlink": os.path.join(
                        relative_lotus2_path_three_back, "OTU.txt"
                    ),
                },
                "primary": {
                    "source": os.path.join(base_lotus_path, "primary"),
                    "symlink": os.path.join(
                        relative_lotus2_path_three_back, "primary"
                    ),
                },
            }

            # Add region-specific source paths for SSU and ITS regions
            if region in ["SSU", "SSUFre"]:
                file_mappings["amf_physeq.Rdata"] = {
                    "source": os.path.join(
                        base_r_output_path,
                        "amf_physeq.Rdata",
                    ),
                    "symlink": os.path.join(
                        relative_r_output_path_three_back,
                        "amf_physeq.Rdata",
                    ),
                }
                file_mappings["report_images/amf_physeq_by_genus.pdf"] = {
                    "source": os.path.join(
                        base_r_output_path, "amf_physeq_by_genus.pdf"
                    ),
                    "symlink": os.path.join(
                        relative_r_output_path_four_back,
                        "amf_physeq_by_genus.pdf",
                    ),
                }
            elif region in ["ITS1", "ITS2"]:
                file_mappings["physeq_fungi.Rdata"] = {
                    "source": os.path.join(
                        base_r_output_path, "physeq_fungi.Rdata"
                    ),
                    "symlink": os.path.join(
                        relative_r_output_path_three_back,
                        "physeq_fungi.Rdata",
                    ),
                }
                file_mappings["ecm_physeq.Rdata"] = {
                    "source": os.path.join(
                        base_r_output_path,
                        "ecm_physeq.Rdata",
                    ),
                    "symlink": os.path.join(
                        relative_r_output_path_three_back,
                        "ecm_physeq.Rdata",
                    ),
                }
                file_mappings["report_images/ecm_physeq_by_genus.pdf"] = {
                    "source": os.path.join(
                        base_r_output_path, "ecm_physeq_by_genus.pdf"
                    ),
                    "symlink": os.path.join(
                        relative_r_output_path_four_back,
                        "ecm_physeq_by_genus.pdf",
                    ),
                }

            # Now check and create symlinks for each item
            for file_name, paths in file_mappings.items():
                symlink_path = os.path.join(results_folder, file_name)
                full_source_path = paths["source"]

                if os.path.exists(full_source_path):
                    # If the symlink exists but is broken, remove it
                    if os.path.islink(symlink_path) and not os.path.exists(
                        symlink_path
                    ):
                        os.unlink(symlink_path)

                    # If there is no valid symlink, create one
                    if not os.path.islink(symlink_path):
                        os.symlink(paths["symlink"], symlink_path)

    @classmethod
    def adapters_count_all(cls):
        with session_scope() as session:
            # Define the condition for "any adapter field is NULL"
            any_adapter_is_null = (
                (SequencingSequencerIDsTable.fwd_read_fwd_adap.is_(None))
                | (SequencingSequencerIDsTable.rev_read_rev_adap.is_(None))
                | (SequencingSequencerIDsTable.fwd_rev_adap.is_(None))
                | (SequencingSequencerIDsTable.fwd_rev_mrg_adap.is_(None))
            )

            # Now use it inside the HAVING clause
            results = (
                session.query(
                    SequencingSamplesTable.sequencingUploadId.label(
                        "upload_id"
                    )
                )
                .join(
                    SequencingSequencerIDsTable,
                    SequencingSamplesTable.id
                    == SequencingSequencerIDsTable.sequencingSampleId,
                )
                .group_by(SequencingSamplesTable.sequencingUploadId)
                .having(
                    func.count(SequencingSequencerIDsTable.id)
                    == func.sum(case((any_adapter_is_null, 1), else_=0))
                )
                .all()
            )

            for row in results:
                logger.info(
                    "Doing counting of adapters for " + str(row.upload_id)
                )
                cls.adapters_count(row.upload_id)

    @classmethod
    def get_excluded_ssu_files(cls, sequencingUploadId):
        """Returns samples with excluded SSU files using standard ORM format."""
        with session_scope() as session:
            results = (
                session.query(
                    SequencingSamplesTable.id, SequencingSamplesTable.SampleID
                )
                .join(
                    SequencingSequencerIDsTable,
                    SequencingSamplesTable.id
                    == SequencingSequencerIDsTable.sequencingSampleId,
                )
                .join(
                    SequencingFilesUploadedTable,
                    SequencingSequencerIDsTable.id
                    == SequencingFilesUploadedTable.sequencerId,
                )
                .filter(
                    SequencingSamplesTable.sequencingUploadId
                    == sequencingUploadId,
                    SequencingSequencerIDsTable.Region == "SSU",
                    SequencingFilesUploadedTable.exclude_from_mapping.is_(
                        True
                    ),
                )
                .group_by(
                    SequencingSamplesTable.id, SequencingSamplesTable.SampleID
                )
                .all()
            )
            return results

    @classmethod
    def get_excluded_its_files(cls, sequencingUploadId):
        """Returns samples with excluded ITS files using standard ORM format."""
        with session_scope() as session:
            results = (
                session.query(
                    SequencingSamplesTable.id, SequencingSamplesTable.SampleID
                )
                .join(
                    SequencingSequencerIDsTable,
                    SequencingSamplesTable.id
                    == SequencingSequencerIDsTable.sequencingSampleId,
                )
                .join(
                    SequencingFilesUploadedTable,
                    SequencingSequencerIDsTable.id
                    == SequencingFilesUploadedTable.sequencerId,
                )
                .filter(
                    SequencingSamplesTable.sequencingUploadId
                    == sequencingUploadId,
                    SequencingSequencerIDsTable.Region.in_(
                        ["ITS1", "ITS2", "Full_ITS", "Full_ITS_LSU"]
                    ),
                    SequencingFilesUploadedTable.exclude_from_mapping.is_(
                        True
                    ),
                )
                .group_by(
                    SequencingSamplesTable.id, SequencingSamplesTable.SampleID
                )
                .all()
            )
            return results
