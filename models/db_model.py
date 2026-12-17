# helpers/db_model.py
from sqlalchemy import (
    Table,
    Column,
    Integer,
    String,
    Boolean,
    DateTime,
    func,
    ForeignKey,
    Float,
    JSON,
    Index,
    Numeric,
    Text,
    Date,
)

from sqlalchemy.orm import relationship, declarative_base
from sqlalchemy.dialects.mysql import MEDIUMTEXT, TEXT as MySQLText
import uuid

Base = declarative_base()

association_table = Table(
    "user_buckets",
    Base.metadata,
    Column("user_id", String(36), ForeignKey("users.id")),
    Column("bucket_id", String(250), ForeignKey("buckets.id")),
)

user_groups_association = Table(
    "user_groups_association",
    Base.metadata,
    Column("user_id", String(36), ForeignKey("users.id")),
    Column("group_id", Integer, ForeignKey("user_groups.id")),
)


class UserTable(Base):
    __tablename__ = "users"

    id = Column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4())
    )
    name = Column(String(255), nullable=False)
    email = Column(String(255), nullable=False)
    profile_pic = Column(String(255), nullable=False)
    admin = Column(Boolean, default=False)
    approved = Column(Boolean, default=False)
    goodgrands_slug = Column(String(50), nullable=True)
    buckets = relationship(
        "BucketTable", secondary=association_table, backref="users"
    )
    groups = relationship(
        "UserGroupsTable",
        secondary=user_groups_association,
        back_populates="users",
    )


class PreapprovedUsersTable(Base):
    __tablename__ = "preapproved_users"

    id = Column(Integer, primary_key=True)
    email = Column(String(255), nullable=False)
    bucket = Column(String(255), nullable=True)
    group_id = Column(Integer, nullable=True)


class UserGroupsTable(Base):
    __tablename__ = "user_groups"

    id = Column(Integer, primary_key=True)
    name = Column(String(255), nullable=False)
    users = relationship(
        "UserTable", secondary=user_groups_association, back_populates="groups"
    )


class BucketTable(Base):
    __tablename__ = "buckets"

    id = Column(String(250), primary_key=True)
    cohort = Column(String(255), nullable=True)


class SequencingUploadsTable(Base):
    __tablename__ = "sequencing_uploads"

    id = Column(Integer, primary_key=True)
    user_id = Column(String(36), ForeignKey("users.id", ondelete="CASCADE"))
    created_at = Column(DateTime, default=func.now())
    updated_at = Column(
        DateTime, default=func.now(), onupdate=func.now(), nullable=True
    )
    project_id = Column(
        String(250), ForeignKey("buckets.id", ondelete="CASCADE")
    )
    latest_metadata_filename = Column(String(255), nullable=True)
    final_metadata_filename = Column(String(255), nullable=True)
    uploads_folder = Column(String(20), nullable=True)
    sequencing_upload_filedata = Column(JSON(none_as_null=True))
    using_scripps = Column(Boolean, default=False)
    Country = Column(String(255), nullable=True)
    Sequencing_platform = Column(String(255), nullable=True)
    Sequencing_facility = Column(String(255), nullable=True)
    Expedition_lead = Column(String(255), nullable=True)
    Collaborators = Column(String(255), nullable=True)
    # Deprecated: superseded by SequencingUploadRegionsTable, which allows
    # any number of regions instead of a hardcoded two. Left in place (and
    # unused by app code) until migration 6502174cd393 is run against
    # production to drop them.
    region_1 = Column(String(255), nullable=True)
    region_1_forward_primer = Column(String(255), nullable=True)
    region_1_reverse_primer = Column(String(255), nullable=True)
    region_2 = Column(String(255), nullable=True)
    region_2_forward_primer = Column(String(255), nullable=True)
    region_2_reverse_primer = Column(String(255), nullable=True)
    Extraction_method = Column(String(255), nullable=True)
    Multiple_sequencing_runs = Column(String(255), nullable=True)
    # Deprecated: see region_1/region_2 note above. Replaced by
    # len(SequencingUpload.get_regions(...)).
    Sequencing_regions_number = Column(Integer, nullable=True)
    metadata_upload_confirmed = Column(Boolean, default=False)
    DNA_conc_instrument = Column(String(255), nullable=True)
    files_uploading_confirmed = Column(Boolean, default=False)
    share_url = Column(String(255), nullable=True)
    share_sync_completed = Column(Boolean, default=False)
    indigenous_territory_status = Column(String(255), nullable=True)
    territory_name = Column(String(255), nullable=True)
    belongs_to_community = Column(Boolean, default=False)
    permits_confirmed = Column(Boolean, default=False)
    collaboration_type = Column(String(255), nullable=True)
    community_contact_info = Column(String(255), nullable=True)
    exclude_from_global_mapping = Column(Boolean, default=False)

    sequencing_upload_regions = relationship(
        "SequencingUploadRegionsTable",
        order_by="SequencingUploadRegionsTable.position",
        cascade="all, delete-orphan",
    )


class SequencingUploadRegionsTable(Base):
    __tablename__ = "sequencing_upload_regions"
    id = Column(Integer, primary_key=True)
    sequencingUploadId = Column(
        Integer, ForeignKey("sequencing_uploads.id", ondelete="CASCADE")
    )
    # 1-based declared order, i.e. the order the user added these
    # regions in on the upload form.
    position = Column(Integer, nullable=False)
    # Resolved via SequencingUpload.get_region(forward_primer,
    # reverse_primer); may be "Other" when no primer pair was declared.
    region = Column(String(255), nullable=True)
    # Primer NAMES (not sequences) -- keys into primer_set_regions.json,
    # e.g. "WANDA"/"AML2". The actual sequences are looked up from there
    # when needed (see helpers.metadata_check.get_sequences_based_on_primers).
    forward_primer = Column(String(255), nullable=True)
    reverse_primer = Column(String(255), nullable=True)

    __table_args__ = (
        Index(
            "uq_upload_position",
            "sequencingUploadId",
            "position",
            unique=True,
        ),
    )


class SequencingAnalysisTable(Base):
    __tablename__ = "sequencing_analysis"
    id = Column(Integer, primary_key=True)
    sequencingUploadId = Column(
        Integer,
        ForeignKey("sequencing_uploads.id", ondelete="CASCADE"),
        nullable=True,
    )
    metaProjectId = Column(
        Integer,
        ForeignKey("meta_projects.id", ondelete="CASCADE"),
        nullable=True,
    )
    sequencingAnalysisTypeId = Column(
        Integer, ForeignKey("sequencing_analysis_types.id")
    )
    created_at = Column(DateTime, default=func.now())
    updated_at = Column(
        DateTime, default=func.now(), onupdate=func.now(), nullable=True
    )
    lotus2_started_at = Column(DateTime)
    lotus2_finished_at = Column(DateTime)
    lotus2_celery_task_id = Column(String(255), nullable=True)
    lotus2_status = Column(String(255), nullable=True)
    lotus2_command = Column(
        MEDIUMTEXT(charset="utf8mb4", collation="utf8mb4_unicode_ci"),
        nullable=True,
    )
    lotus2_result = Column(
        MEDIUMTEXT(charset="utf8mb4", collation="utf8mb4_unicode_ci"),
        nullable=True,
    )
    rscripts_started_at = Column(DateTime)
    rscripts_finished_at = Column(DateTime)
    rscripts_celery_task_id = Column(String(255), nullable=True)
    rscripts_status = Column(String(255), nullable=True)
    rscripts_result = Column(
        MEDIUMTEXT(charset="utf8mb4", collation="utf8mb4_unicode_ci"),
        nullable=True,
    )
    parameters = Column(JSON(none_as_null=True))
    # Define the relationship to OTU
    otus = relationship(
        "OTU",
        back_populates="sequencing_analysis",
        cascade="all, delete-orphan",  # Enable cascading delete
    )


class SequencingAnalysisSampleRichnessTable(Base):
    __tablename__ = "sequencing_analysis_sample_richness"
    id = Column(Integer, primary_key=True)
    analysis_id = Column(
        Integer,
        ForeignKey("sequencing_analysis.id", ondelete="CASCADE"),
        nullable=False,
    )
    sample_id = Column(
        Integer,
        ForeignKey("sequencing_samples.id", ondelete="CASCADE"),
        nullable=False,
    )
    observed = Column(Float, nullable=True)
    estimator = Column(Float, nullable=True)
    est_s_e = Column(Float, nullable=True)
    x95_percent_lower = Column(Float, nullable=True)
    x95_percent_upper = Column(Float, nullable=True)
    seq_depth = Column(Float, nullable=True)

    # Optional: Add timestamps for auditing purposes
    created_at = Column(DateTime, default=func.now())


class SequencingAnalysisTypesTable(Base):
    __tablename__ = "sequencing_analysis_types"
    id = Column(Integer, primary_key=True)
    name = Column(String(255), nullable=True)
    region = Column(String(255), nullable=True)
    parameters = Column(JSON(none_as_null=True))


class SequencingSamplesTable(Base):
    __tablename__ = "sequencing_samples"
    id = Column(Integer, primary_key=True)
    sequencingUploadId = Column(
        Integer, ForeignKey("sequencing_uploads.id", ondelete="CASCADE")
    )
    SampleID = Column(String(255), nullable=True)
    Site_name = Column(String(255), nullable=True)
    Latitude = Column(String(255), nullable=True)
    Longitude = Column(String(255), nullable=True)
    Vegetation = Column(String(255), nullable=True)
    Land_use = Column(String(255), nullable=True)
    Agricultural_land = Column(String(255), nullable=True)
    Ecosystem = Column(String(255), nullable=True)
    resolve_ecoregion_id = Column(
        Integer,
        ForeignKey("resolve_ecoregions.id", ondelete="SET NULL"),
        nullable=True,
    )
    BaileysEcoregion = Column(String(255), nullable=True)
    Grid_Size = Column(String(255), nullable=True)
    Soil_depth = Column(String(255), nullable=True)
    Transport_refrigeration = Column(String(255), nullable=True)
    Drying = Column(String(255), nullable=True)
    Date_collected = Column(String(255), nullable=True)
    DNA_concentration_ng_ul = Column(String(255), nullable=True)
    Elevation = Column(String(255), nullable=True)
    Sample_type = Column(String(255), nullable=True)
    Sample_or_Control = Column(String(255), nullable=True)
    IndigenousPartnership = Column(Boolean, default=False)
    Notes = Column(
        MySQLText(charset="utf8mb4", collation="utf8mb4_unicode_ci"),
        nullable=True,
    )
    sequencer_ids = relationship(
        "SequencingSequencerIDsTable", backref="sample"
    )
    extracolumns_json = Column(JSON(none_as_null=True))
    otus = relationship(
        "OTU", back_populates="sample", cascade="all, delete-orphan"
    )

    # Relationship with ResolveEcoregionsTable
    resolve_ecoregion = relationship(
        "ResolveEcoregionsTable", back_populates="sequencing_samples"
    )


class SequencingSamplePhotoTable(Base):
    __tablename__ = "sequencing_sample_photos"

    id = Column(Integer, primary_key=True, autoincrement=True)
    sequencing_sample_id = Column(
        Integer,
        ForeignKey("sequencing_samples.id", ondelete="CASCADE"),
        nullable=False,
    )
    source_mobile_photo_id = Column(
        Integer,
        ForeignKey("mobile_app_staging_photos.id", ondelete="SET NULL"),
        nullable=True,
    )
    file_path = Column(String(500), nullable=False)
    original_filename = Column(String(255), nullable=True)
    content_hash = Column(String(32), nullable=True)
    coords_extracted = Column(Boolean, nullable=True, default=False)
    received_at = Column(DateTime, nullable=True)
    transferred_at = Column(DateTime, nullable=False, default=func.now())

    __table_args__ = (
        Index("idx_ssp_sequencing_sample_id", "sequencing_sample_id"),
    )


class SequencingSequencerIDsTable(Base):
    __tablename__ = "sequencing_sequencer_ids"
    id = Column(Integer, primary_key=True)
    sequencingSampleId = Column(
        Integer, ForeignKey("sequencing_samples.id", ondelete="CASCADE")
    )
    SequencerID = Column(String(255), nullable=True)
    Region = Column(String(25), nullable=True)
    sequencing_run = Column(String(255), nullable=True)
    Index_1 = Column(String(100), nullable=True)
    Index_2 = Column(String(100), nullable=True)
    fwd_read_fwd_adap = Column(Integer, nullable=True)
    rev_read_rev_adap = Column(Integer, nullable=True)
    fwd_rev_adap = Column(Integer, nullable=True)
    fwd_rev_mrg_adap = Column(Integer, nullable=True)
    read_length_min = Column(Integer, nullable=True)
    read_length_max = Column(Integer, nullable=True)
    read_length_avg = Column(Float, nullable=True)
    # Accepted (High/Mid qual) read counts parsed from LotuS_progout.log
    # when a lotus2 analysis finishes (see
    # helpers/lotus2.py::update_sequencer_read_stats_from_progout).
    # Populated only while every analysis type run for this region agrees;
    # if any two disagree these are cleared back to NULL and the full
    # per-analysis-type breakdown in progout_stats_by_analysis_type should
    # be shown instead.
    progout_accepted_high_qual = Column(Integer, nullable=True)
    progout_accepted_mid_qual = Column(Integer, nullable=True)
    # {analysis_type_name: {"high_qual": int, "mid_qual": int}}, accumulated
    # across every analysis type run for this sample/region so far.
    progout_stats_by_analysis_type = Column(JSON(none_as_null=True))


class SequencingFilesUploadedTable(Base):
    __tablename__ = "sequencing_files_uploaded"
    id = Column(Integer, primary_key=True)
    sequencerId = Column(
        Integer, ForeignKey("sequencing_sequencer_ids.id", ondelete="CASCADE")
    )
    original_filename = Column(String(255), nullable=True)
    new_name = Column(String(255), nullable=True)
    md5 = Column(String(50), nullable=True)
    exclude_from_mapping = Column(Boolean, default=False)
    total_sequences_number = Column(Integer, nullable=True)
    bucket_upload_progress = Column(Integer, nullable=True)
    primer_occurrences_count = Column(Integer, nullable=True)


class SequencingCompanyUploadTable(Base):
    __tablename__ = "sequencing_company_uploads"
    id = Column(Integer, primary_key=True)
    user_id = Column(String(36), ForeignKey("users.id", ondelete="CASCADE"))
    created_at = Column(DateTime, default=func.now())
    uploads_folder = Column(String(20), nullable=True)
    csv_filename = Column(String(255), nullable=True)
    tar_filename = Column(String(255), nullable=True)


class SequencingCompanyInputTable(Base):
    __tablename__ = "sequencing_company_input"
    id = Column(Integer, primary_key=True)
    sequencingCompanyUploadId = Column(
        Integer,
        ForeignKey("sequencing_company_uploads.id", ondelete="CASCADE"),
    )
    sample_number = Column(String(255), nullable=True)
    sample_id = Column(String(255), nullable=True)
    sequencer_id = Column(String(255), nullable=True)
    sequencing_provider = Column(String(255), nullable=True)
    project = Column(String(50), nullable=True)
    region = Column(String(50), nullable=True)
    index_1 = Column(String(50), nullable=True)
    barcode_2 = Column(String(50), nullable=True)


# Domain Table
class Domain(Base):
    __tablename__ = "taxonomy_domain"
    id = Column(Integer, primary_key=True)
    name = Column(String(255), unique=True, nullable=False)  # Max length 255

    phyla = relationship(
        "Phylum", back_populates="domain", cascade="all, delete-orphan"
    )


# Phylum Table
class Phylum(Base):
    __tablename__ = "taxonomy_phylum"
    id = Column(Integer, primary_key=True)
    name = Column(String(255), nullable=False)
    domain_id = Column(
        Integer, ForeignKey("taxonomy_domain.id"), nullable=False
    )

    domain = relationship("Domain", back_populates="phyla")
    classes = relationship(
        "Class", back_populates="phylum", cascade="all, delete-orphan"
    )


# Class Table
class Class(Base):
    __tablename__ = "taxonomy_class"
    id = Column(Integer, primary_key=True)
    name = Column(String(255), nullable=False)
    phylum_id = Column(
        Integer, ForeignKey("taxonomy_phylum.id"), nullable=False
    )

    phylum = relationship("Phylum", back_populates="classes")
    orders = relationship(
        "Order", back_populates="class_", cascade="all, delete-orphan"
    )


# Order Table
class Order(Base):
    __tablename__ = "taxonomy_order"
    id = Column(Integer, primary_key=True)
    name = Column(String(255), nullable=False)
    class_id = Column(Integer, ForeignKey("taxonomy_class.id"), nullable=False)

    class_ = relationship("Class", back_populates="orders")
    families = relationship(
        "Family", back_populates="order", cascade="all, delete-orphan"
    )


# Family Table
class Family(Base):
    __tablename__ = "taxonomy_family"
    id = Column(Integer, primary_key=True)
    name = Column(String(255), nullable=False)
    order_id = Column(Integer, ForeignKey("taxonomy_order.id"), nullable=False)

    order = relationship("Order", back_populates="families")
    genera = relationship(
        "Genus", back_populates="family", cascade="all, delete-orphan"
    )


# Genus Table
class Genus(Base):
    __tablename__ = "taxonomy_genus"
    id = Column(Integer, primary_key=True)
    name = Column(String(255), nullable=False)
    family_id = Column(
        Integer, ForeignKey("taxonomy_family.id"), nullable=False
    )

    family = relationship("Family", back_populates="genera")
    species = relationship(
        "Species", back_populates="genus", cascade="all, delete-orphan"
    )


# Species Table
class Species(Base):
    __tablename__ = "taxonomy_species"
    id = Column(Integer, primary_key=True)
    name = Column(String(255), nullable=False)
    genus_id = Column(Integer, ForeignKey("taxonomy_genus.id"), nullable=False)

    genus = relationship("Genus", back_populates="species")


# Taxonomy Table
class Taxonomy(Base):
    __tablename__ = "taxonomy"
    id = Column(Integer, primary_key=True)
    domain_id = Column(
        Integer, ForeignKey("taxonomy_domain.id"), nullable=False
    )
    phylum_id = Column(
        Integer, ForeignKey("taxonomy_phylum.id"), nullable=True
    )
    class_id = Column(Integer, ForeignKey("taxonomy_class.id"), nullable=True)
    order_id = Column(Integer, ForeignKey("taxonomy_order.id"), nullable=True)
    family_id = Column(
        Integer, ForeignKey("taxonomy_family.id"), nullable=True
    )
    genus_id = Column(Integer, ForeignKey("taxonomy_genus.id"), nullable=True)
    species_id = Column(
        Integer, ForeignKey("taxonomy_species.id"), nullable=True
    )

    domain = relationship("Domain")
    phylum = relationship("Phylum")
    class_ = relationship("Class")
    order = relationship("Order")
    family = relationship("Family")
    genus = relationship("Genus")
    species = relationship("Species")


# OTU Table
class OTU(Base):
    __tablename__ = "otu"

    id = Column(Integer, primary_key=True)
    sample_id = Column(
        Integer, ForeignKey("sequencing_samples.id"), nullable=False
    )
    taxonomy_id = Column(Integer, ForeignKey("taxonomy.id"), nullable=False)
    abundance = Column(Integer, nullable=True)
    sequencing_analysis_id = Column(
        Integer, ForeignKey("sequencing_analysis.id"), nullable=False
    )
    ecm_flag = Column(Boolean, default=False, nullable=False)

    sample = relationship("SequencingSamplesTable", back_populates="otus")
    taxonomy = relationship("Taxonomy")
    sequencing_analysis = relationship("SequencingAnalysisTable")

    __table_args__ = (
        Index("idx_ecm_flag", ecm_flag),  # Simple index for ecm_flag
        Index(
            "idx_ecm_sample", ecm_flag, sample_id
        ),  # Composite index for ecm_flag + sample_id
        Index(
            "idx_ecm_taxonomy", ecm_flag, taxonomy_id
        ),  # Composite index for ecm_flag + taxonomy_id
        Index(
            "idx_ecm_analysis", ecm_flag, sequencing_analysis_id
        ),  # Composite index for ecm_flag + sequencing_analysis_id
    )


class ResolveEcoregionsTable(Base):
    __tablename__ = "resolve_ecoregions"

    id = Column(Integer, primary_key=True, autoincrement=True)
    FID = Column(Integer, nullable=False)
    OBJECTID = Column(Integer, nullable=False)
    ecoregion_name = Column(String(255), nullable=True)
    biome_number = Column(Integer, nullable=True)
    biome_name = Column(String(255), nullable=True)
    realm_name = Column(String(255), nullable=True)
    ecoregion_biome = Column(String(255), nullable=True)
    nature_needs_half_number = Column(Integer, nullable=True)
    ecoregion_unique_id = Column(Integer, nullable=True)
    shape_leng = Column(Float, nullable=True)
    nature_needs_half_description = Column(String(255), nullable=True)
    color = Column(String(50), nullable=True)
    biome_color = Column(String(50), nullable=True)
    nature_needs_half_color = Column(String(50), nullable=True)
    license = Column(String(255), nullable=True)
    shape_area = Column(Float, nullable=True)
    shape_length = Column(Float, nullable=True)

    # Relationship to ExternalSamplingTable
    external_samples = relationship(
        "ExternalSamplingTable", back_populates="ecoregion"
    )
    # Define relationship with sequencing_samples
    sequencing_samples = relationship(
        "SequencingSamplesTable",
        back_populates="resolve_ecoregion",
        cascade="save-update",
    )


class ExternalSamplingTable(Base):
    __tablename__ = "external_sampling"

    id = Column(Integer, primary_key=True, autoincrement=True)
    sample_id = Column(String(255), nullable=True)
    dna_region = Column(String(3), nullable=True)
    longitude = Column(String(255), nullable=True)
    latitude = Column(String(255), nullable=True)

    # Foreign Key Relationship
    resolve_ecoregion_id = Column(
        Integer, ForeignKey("resolve_ecoregions.id"), nullable=True
    )
    ecoregion = relationship(
        "ResolveEcoregionsTable", back_populates="external_samples"
    )

    __table_args__ = (Index("idx_dna_region", dna_region),)


class AppConfigurationTable(Base):
    __tablename__ = "app_configuration"

    id = Column(Integer, primary_key=True, autoincrement=True)
    label = Column(String(255), nullable=True)
    description = Column(String(255), nullable=True)
    value = Column(String(255), nullable=True)


class MetaProjectsTable(Base):
    __tablename__ = "meta_projects"
    id = Column(Integer, primary_key=True)
    name = Column(String(255), nullable=False)
    user_id = Column(String(36), ForeignKey("users.id", ondelete="CASCADE"))
    results_folder = Column(String(255), nullable=True)
    share_url = Column(String(255), nullable=True)
    share_sync_completed = Column(Boolean, default=False)
    created_at = Column(DateTime, default=func.now())
    updated_at = Column(
        DateTime, default=func.now(), onupdate=func.now(), nullable=True
    )
    # Many-to-Many relationship with SequencingUploadsTable
    uploads = relationship(
        "SequencingUploadsTable",
        secondary="meta_project_uploads",
        backref="meta_projects",
    )


class MetaProjectUploadsTable(Base):
    __tablename__ = "meta_project_uploads"
    id = Column(Integer, primary_key=True)
    meta_project_id = Column(
        Integer,
        ForeignKey("meta_projects.id", ondelete="CASCADE"),
        nullable=False,
    )
    sequencing_upload_id = Column(
        Integer,
        ForeignKey("sequencing_uploads.id", ondelete="CASCADE"),
        nullable=False,
    )


class MobileAppStagingSampleTable(Base):
    __tablename__ = "mobile_app_staging_samples"

    id = Column(Integer, primary_key=True, autoincrement=True)
    sample_id = Column(String(100), nullable=False)
    project_id = Column(
        Integer, ForeignKey("mobile_app_projects.id"), nullable=False
    )
    project_name = Column(String(255), nullable=True)
    submitter_id = Column(String(255), nullable=False)
    date_collected = Column(Date, nullable=False)
    latitude = Column(Numeric(10, 6), nullable=True)
    longitude = Column(Numeric(10, 6), nullable=True)
    accuracy = Column(Numeric(10, 2), nullable=True)
    elevation = Column(Numeric(8, 2), nullable=True)
    sample_type = Column(String(50), nullable=True)
    sample_or_control = Column(
        String(20), nullable=False, default="True sample"
    )
    transport = Column(String(100), nullable=True)
    drying = Column(String(100), nullable=True)
    soil_depth = Column(String(20), nullable=True)
    grid_size = Column(String(24), nullable=True)
    land_use = Column(String(50), nullable=True)
    agricultural = Column(String(10), nullable=True)
    vegetation = Column(String(500), nullable=True)
    notes = Column(Text, nullable=True)
    dna_concentration_ng_ul = Column(String(50), nullable=True)
    extra_data = Column(JSON(none_as_null=True))
    received_at = Column(DateTime, nullable=False, default=func.now())
    transferred_to_upload_id = Column(
        Integer,
        ForeignKey("sequencing_uploads.id", ondelete="SET NULL"),
        nullable=True,
    )
    transferred_at = Column(DateTime, nullable=True)

    __table_args__ = (
        Index("idx_mss_project_id", "project_id"),
        Index("idx_mss_submitter_id", "submitter_id"),
        Index("idx_mss_date_collected", "date_collected"),
        Index("idx_mss_transferred_to_upload_id", "transferred_to_upload_id"),
    )


class MobileAppProjectTable(Base):
    __tablename__ = "mobile_app_projects"

    id = Column(Integer, primary_key=True, autoincrement=True)
    project_id = Column(String(36), nullable=False, unique=True)
    name = Column(String(255), nullable=False)
    submitter_id = Column(String(255), nullable=False)
    created_at = Column(DateTime, nullable=False, default=func.now())
    updated_at = Column(
        DateTime, nullable=False, default=func.now(), onupdate=func.now()
    )

    __table_args__ = (Index("idx_map_project_id", "project_id"),)


class MobileAppStagingPhotoTable(Base):
    __tablename__ = "mobile_app_staging_photos"

    id = Column(Integer, primary_key=True, autoincrement=True)
    sample_id = Column(String(100), nullable=False)
    project_id = Column(
        Integer, ForeignKey("mobile_app_projects.id"), nullable=True
    )
    submitter_id = Column(String(255), nullable=False)
    file_path = Column(String(500), nullable=False)
    original_filename = Column(String(255), nullable=True)
    content_hash = Column(String(32), nullable=True)
    coords_extracted = Column(Boolean, nullable=True, default=False)
    received_at = Column(DateTime, nullable=False, default=func.now())

    __table_args__ = (
        Index("idx_msph_sample_id", "sample_id"),
        Index("idx_msph_submitter_id", "submitter_id"),
    )
