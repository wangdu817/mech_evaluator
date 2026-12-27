use crate::{Fault, local_fault};
use std::fs::{self, File, OpenOptions};
use std::io::{self, Read};
use std::os::windows::fs::{MetadataExt, OpenOptionsExt};
use std::path::{Path, PathBuf};
use uuid::Uuid;

const REPARSE: u32 = 0x400;
const OPEN_REPARSE: u32 = 0x0020_0000;
const BACKUP_SEMANTICS: u32 = 0x0200_0000;
const SHARE_READ_WRITE: u32 = 3;
const MAX_PACKAGE_BYTES: u64 = 64 * 1024 * 1024 * 1024;

pub struct PackageIngress {
    path: PathBuf,
    reference: String,
    _root: File,
    _exchange: File,
}

fn unavailable(_: io::Error) -> Fault {
    local_fault("NotAvailable", "Could not stage the selected result for L2")
}

fn directory_guard(path: &Path) -> Result<File, Fault> {
    let handle = OpenOptions::new().read(true).share_mode(SHARE_READ_WRITE)
        .custom_flags(OPEN_REPARSE | BACKUP_SEMANTICS).open(path).map_err(unavailable)?;
    let metadata = handle.metadata().map_err(unavailable)?;
    if !metadata.is_dir() || metadata.file_attributes() & REPARSE != 0 {
        return Err(local_fault("Forbidden", "Result staging directory is a link or a non-directory"));
    }
    Ok(handle)
}

impl PackageIngress {
    pub fn stage(root: &Path, source: &Path) -> Result<Self, Fault> {
        if !source.file_name().and_then(|name| name.to_str())
            .is_some_and(|name| name.to_ascii_lowercase().ends_with(".ptresult.zip")) {
            return Err(local_fault("Forbidden", "Select a standalone .ptresult.zip package"));
        }
        for ancestor in source.ancestors() {
            let metadata = fs::symlink_metadata(ancestor).map_err(unavailable)?;
            if metadata.file_attributes() & REPARSE != 0 {
                return Err(local_fault("Forbidden", "Linked or reparse-point sources cannot be opened"));
            }
        }
        let file = OpenOptions::new().read(true).share_mode(1).custom_flags(OPEN_REPARSE)
            .open(source).map_err(unavailable)?;
        let metadata = file.metadata().map_err(unavailable)?;
        if !metadata.is_file() || metadata.file_attributes() & REPARSE != 0 ||
            metadata.len() == 0 || metadata.len() > MAX_PACKAGE_BYTES {
            return Err(local_fault("InvalidRequest", "The result package is empty, linked or too large"));
        }

        let root_guard = directory_guard(root)?;
        let exchange = root.join("exchange");
        match fs::create_dir(&exchange) {
            Ok(()) => (),
            Err(error) if error.kind() == io::ErrorKind::AlreadyExists => (),
            Err(error) => return Err(unavailable(error)),
        }
        let exchange_guard = directory_guard(&exchange)?;
        let filename = format!("incoming-{}.ptresult.zip", Uuid::new_v4().simple());
        let path = exchange.join(&filename);
        let mut output = OpenOptions::new().write(true).create_new(true).open(&path).map_err(unavailable)?;
        let incoming = Self {
            path, reference: format!("exchange/{filename}"), _root: root_guard, _exchange: exchange_guard,
        };
        let copied = io::copy(&mut file.take(metadata.len() + 1), &mut output);
        drop(output);
        if copied.map_err(unavailable)? != metadata.len() {
            return Err(local_fault("RevisionConflict", "Selected package changed during staging"));
        }
        Ok(incoming)
    }

    pub fn reference(&self) -> &str { &self.reference }
}

impl Drop for PackageIngress {
    fn drop(&mut self) {
        let _ = fs::remove_file(&self.path);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn ingress_requires_a_standalone_package_suffix_before_access() {
        let error = PackageIngress::stage(Path::new("."), Path::new("unselected.txt")).err().unwrap();
        assert_eq!(error.code, "Forbidden");
    }
}
