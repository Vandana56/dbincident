from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://postgres:postgres@localhost:5432/incidents"
    gemini_api_key: str = ""
    gemini_model: str = "gemini-2.0-flash"
    embedding_model: str = "sentence-transformers/all-MiniLM-L6-v2"
    chunk_size: int = 800        # tokens (see README: MiniLM truncates at 256)
    chunk_overlap: int = 120
    top_k: int = 5
    db_incident_threshold: float = 0.35
    breach_model_path: str = "models/sla_breach.joblib"
    severity_model_path: str = "models/severity.joblib"
    # monitoring / anomaly detection
    monitor_enabled: bool = True
    monitor_interval_sec: int = 30
    monitor_targets: str = ""            # "name=url;name2=url2"; empty -> this app's own database as "local"
    monitor_environment: str = "production"
    baseline_window: int = 120
    anomaly_z: float = 5.0
    snapshot_include_query_text: bool = True
    retention_days: int = 14
    # escalation / notifications
    escalation_interval_sec: int = 60
    notify_channels: str = "log"         # comma list: log,slack,email
    slack_webhook_url: str = ""
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = "incidents@localhost"
    public_base_url: str = "http://localhost:8000"
    vector_collection: str = "incident_history"


settings = Settings()
