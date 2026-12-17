terraform {
  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 5.0"
    }
    archive = {
      source  = "hashicorp/archive"
      version = "~> 2.4"
    }
  }
}

provider "google" {
  project     = var.project_id
  region      = var.region
}

# Enable Firestore API
resource "google_project_service" "firestore" {
  service            = "firestore.googleapis.com"
  disable_on_destroy = false
}

# Create Firestore Database (Native mode)
resource "google_firestore_database" "database" {
  name        = "personal-records-store"
  location_id = var.region
  type        = "FIRESTORE_NATIVE"
  depends_on  = [google_project_service.firestore]
}

# Grant Service Account access to Firestore
resource "google_project_iam_member" "firestore_user" {
  project = var.project_id
  role    = "roles/datastore.user"
  member  = "serviceAccount:${google_service_account.sync_sa.email}"
}

# 1. Zip local function source
data "archive_file" "function_zip" {
  type        = "zip"
  source_dir  = "${path.module}/../bankLoggingFunction"
  output_path = "${path.module}/bankLoggingFunction.zip"
}

# 2. Cloud Storage bucket to stage code
resource "google_storage_bucket" "source_bucket" {
  name                        = "${var.project_id}-gcf-source"
  location                    = var.region
  uniform_bucket_level_access = true
}

resource "google_storage_bucket_object" "source_zip" {
  name   = "source-${data.archive_file.function_zip.output_md5}.zip"
  bucket = google_storage_bucket.source_bucket.name
  source = data.archive_file.function_zip.output_path
}

# 3. Dedicated Service Account
resource "google_service_account" "sync_sa" {
  account_id   = "revolut-sync-sa"
  display_name = "Revolut Sync Service Account"
}

# 4. Cloud Function (2nd Gen)
resource "google_cloudfunctions2_function" "revolut_function" {
  name        = "revolut-sync-function"
  location    = var.region
  description = "Syncs Revolut transactions to Google Sheets"

  build_config {
    runtime     = "python311"
    entry_point = "sync_revolut"
    source {
      storage_source {
        bucket = google_storage_bucket.source_bucket.name
        object = google_storage_bucket_object.source_zip.name
      }
    }
  }

  service_config {
    max_instance_count    = 1
    timeout_seconds       = 180
    service_account_email = google_service_account.sync_sa.email

    environment_variables = {
      EB_APP_ID      = var.eb_app_id
      EB_ACCOUNT_ID  = var.eb_account_id
      SPREADSHEET_ID = var.spreadsheet_id
      EB_PRIVATE_KEY = file("${path.module}/constants/ca8f898c-d201-4521-9814-3fcd63f791dd.pem")
    }
  }
}

# 5. Allow Service Account to invoke the Function
resource "google_cloud_run_service_iam_member" "invoker" {
  location = google_cloudfunctions2_function.revolut_function.location
  service  = google_cloudfunctions2_function.revolut_function.service_config[0].service
  role     = "roles/run.invoker"
  member   = "serviceAccount:${google_service_account.sync_sa.email}"
}

# 6. Cloud Scheduler (Runs every 6 hours)
resource "google_cloud_scheduler_job" "sync_schedule" {
  name             = "trigger-revolut-sync"
  schedule         = "0 */6 * * *"
  time_zone        = "Etc/UTC"
  attempt_deadline = "320s"

  http_target {
    http_method = "POST"
    uri         = google_cloudfunctions2_function.revolut_function.service_config[0].uri

    oidc_token {
      service_account_email = google_service_account.sync_sa.email
    }
  }
}

output "service_account_email" {
  value       = google_service_account.sync_sa.email
  description = "Share your Google Sheet with this email address."
}

# 1. Zip the new local function source
data "archive_file" "new_function_zip" {
  type        = "zip"
  source_dir  = "${path.module}/../googleWalletLoggingFunction"
  output_path = "${path.module}/googleWalletLoggingFunction.zip"
}

# 2. Upload the zipped code to your existing Cloud Storage bucket
resource "google_storage_bucket_object" "new_source_zip" {
  name   = "new-source-${data.archive_file.new_function_zip.output_md5}.zip"
  bucket = google_storage_bucket.source_bucket.name
  source = data.archive_file.new_function_zip.output_path
}

# 3. Create the Cloud Run Function (2nd Gen)
resource "google_cloudfunctions2_function" "googlewallet_function" {
  name        = "googlewallet-logging-function"
  location    = var.region
  description = "A new HTTPS Cloud Run function"

  build_config {
    runtime     = "python311"
    entry_point = "googlewallet_logging_function" # Must match the def name in main.py
    source {
      storage_source {
        bucket = google_storage_bucket.source_bucket.name
        object = google_storage_bucket_object.new_source_zip.name
      }
    }
  }

  service_config {
    max_instance_count = 1
    timeout_seconds    = 60
    available_memory   = "256M"
  }
}

# 4. Make the endpoint publicly accessible (Optional)
# If you want it restricted like your bank function, change "allUsers" to your service account email.
resource "google_cloud_run_service_iam_member" "new_invoker" {
  location = google_cloudfunctions2_function.googlewallet_function.location
  service  = google_cloudfunctions2_function.googlewallet_function.name
  role     = "roles/run.invoker"
  member   = "allUsers" 
}

# 5. Output the HTTPS URL so you can easily call it
output "new_function_url" {
  value       = google_cloudfunctions2_function.googlewallet_function.service_config[0].uri
  description = "The HTTPS trigger URL for the new function"
}

# ==========================================
# BigQuery & Location Logging Function
# ==========================================

# 1. Enable BigQuery API
resource "google_project_service" "bigquery" {
  service            = "bigquery.googleapis.com"
  disable_on_destroy = false
}

# 2. Dedicated Service Account for Location Ingestion
resource "google_service_account" "location_sa" {
  account_id   = "location-logger-sa"
  display_name = "Location Logger Service Account"
}

# 3. Create BigQuery Dataset
resource "google_bigquery_dataset" "location_dataset" {
  dataset_id  = "location_tracking"
  description = "Stores daily Tasker GPS and activity recognition logs"
  location    = var.region
  depends_on  = [google_project_service.bigquery]
}

# 4. Create BigQuery Table (Partitioned by ingestion date)
resource "google_bigquery_table" "raw_location_logs" {
  dataset_id          = google_bigquery_dataset.location_dataset.dataset_id
  table_id            = "raw_logs"
  deletion_protection = false # Set to true once you have production data you want to protect

  time_partitioning {
    type  = "DAY"
    field = "ingested_at"
  }

  schema = jsonencode([
    {
      name        = "timestamp"
      type        = "STRING"
      mode        = "NULLABLE"
      description = "Raw %DATE %TIME string recorded by Tasker"
    },
    {
      name        = "ingested_at"
      type        = "TIMESTAMP"
      mode        = "REQUIRED"
      description = "UTC timestamp when the batch was loaded into BigQuery"
    },
    {
      name = "latitude"
      type = "FLOAT"
      mode = "NULLABLE"
    },
    {
      name = "longitude"
      type = "FLOAT"
      mode = "NULLABLE"
    },
    {
      name = "accuracy"
      type = "FLOAT"
      mode = "NULLABLE"
    },
    {
      name = "activity"
      type = "STRING"
      mode = "NULLABLE"
    }
  ])
}

# 5. Grant Service Account BigQuery Permissions
# Needed to run batch load jobs in the project
resource "google_project_iam_member" "location_bq_job_user" {
  project = var.project_id
  role    = "roles/bigquery.jobUser"
  member  = "serviceAccount:${google_service_account.location_sa.email}"
}

# Needed to append data into the location_tracking dataset
resource "google_bigquery_dataset_iam_member" "location_bq_data_editor" {
  dataset_id = google_bigquery_dataset.location_dataset.dataset_id
  role       = "roles/bigquery.dataEditor"
  member     = "serviceAccount:${google_service_account.location_sa.email}"
}

# 6. Zip the local location logging function source
data "archive_file" "location_function_zip" {
  type        = "zip"
  source_dir  = "${path.module}/../locationLoggingFunction"
  output_path = "${path.module}/locationLoggingFunction.zip"
}

# 7. Upload the zipped code to your existing Cloud Storage bucket
resource "google_storage_bucket_object" "location_source_zip" {
  name   = "location-source-${data.archive_file.location_function_zip.output_md5}.zip"
  bucket = google_storage_bucket.source_bucket.name
  source = data.archive_file.location_function_zip.output_path
}

# 8. Create the Cloud Run Function (2nd Gen)
resource "google_cloudfunctions2_function" "location_logging_function" {
  name        = "location-logging-function"
  location    = var.region
  description = "Receives daily NDJSON location payloads from Tasker and loads them into BigQuery"

  build_config {
    runtime     = "python311"
    entry_point = "log_location_request"
    source {
      storage_source {
        bucket = google_storage_bucket.source_bucket.name
        object = google_storage_bucket_object.location_source_zip.name
      }
    }
  }

  service_config {
    min_instance_count               = 0
    max_instance_count               = 1
    max_instance_request_concurrency = 1
    timeout_seconds                  = 60
    available_memory      = "512M"
    service_account_email = google_service_account.location_sa.email

    environment_variables = {
      PROJECT_ID = var.project_id
      BQ_DATASET = google_bigquery_dataset.location_dataset.dataset_id
      BQ_TABLE   = google_bigquery_table.raw_location_logs.table_id
    }
  }
}

# 9. Allow Tasker to call the HTTPS endpoint
resource "google_cloud_run_service_iam_member" "location_invoker" {
  location = google_cloudfunctions2_function.location_logging_function.location
  service  = google_cloudfunctions2_function.location_logging_function.name
  role     = "roles/run.invoker"
  member   = "allUsers"
}

# 10. Output the HTTPS URL to paste into Tasker
output "location_function_url" {
  value       = google_cloudfunctions2_function.location_logging_function.service_config[0].uri
  description = "The HTTPS trigger URL for the Tasker location logger"
}