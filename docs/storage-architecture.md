# Private storage foundation

STORAGE_BACKEND=local uses STORAGE_ROOT (default backend/data/private-storage when launched from backend). This directory is ignored and is never mounted as static web content. StorageObject rows retain UUID, random object key, safe original filename, size, MIME, SHA-256, purpose, backend, owner subject and deletion timestamp. Product images, knowledge files and complaint attachments have relational metadata links.

The Storage protocol defines put/read/delete. SupabaseStorage is an explicit unavailable adapter placeholder: no SDK, credentials or cloud connection are required or claimed. A configured unsupported backend fails closed.

Uploads accept raw binary bodies, not multipart. The request streams with a 5 MiB default cap. Allowlisted purposes/types, safe filename validation, UTF-8/control validation for text and file signature checks reject common invalid inputs. Generated object keys are 32 lowercase hex characters; traversal and symlink object paths are rejected. New files use exclusive creation and restrictive mode where supported. On Windows, ensure the private directory ACL grants access only to the developer/service account; chmod is not a full ACL policy.

Every route requires the explicit development-only bearer token boundary. Files also enforce stored owner_subject equality, return generic 404 for unauthorized ownership, force attachment download, set nosniff and no-store. The shared development token represents one operator; it is NOT production staff authentication or per-staff RBAC.

Upload metadata and audit event commit together. A database failure triggers physical cleanup. Delete first commits a tombstone and audit event (immediately denying access), then removes the file. Failed physical deletes can be retried using `python -m app.services.storage_cleanup --apply`; omit --apply for a count-only dry run. No live/untombstoned file is selected. Process crashes can leave orphan files after upload; reconcile them manually against metadata with backups before removal. No blanket recursive cleanup is implemented.

Limitations: file signatures are not antivirus or full document/image parsing; files remain untrusted. Before production add malware quarantine/scanning, per-user authorization, upload rate quotas, streaming large downloads, retention/legal-hold rules, authenticated audit identity and verified ACLs. Do not use development uploads for real customer material.

Future Bristo-owned Supabase: use a private bucket, backend-only service credentials, approved object authorization, short-lived signed downloads if needed, bucket policies, encrypted transport, verified checksums during migration and dual-read/cutover rollback planning. Never place service-role secrets in VITE variables. No Supabase connection exists today.
