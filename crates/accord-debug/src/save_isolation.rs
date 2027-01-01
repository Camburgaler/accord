use std::{
    collections::HashMap,
    env,
    ffi::c_void,
    fs::{self, File, OpenOptions},
    io::{self, Read, Seek, SeekFrom, Write},
    os::windows::{ffi::OsStrExt, fs::OpenOptionsExt, io::AsRawHandle},
    path::{Path, PathBuf},
    time::{SystemTime, UNIX_EPOCH},
};

use crate::{
    extension_patch::{
        PatchEncoding, PatchReport, check_patch_site, patch_save_extension, verify_executable,
    },
    sha256::{hash_file, hex},
};

const NORMAL_SAVE: &str = "ER0000.sl2";
const DEBUG_SAVE: &str = "ER0000.ad2";
const NORMAL_BACKUP: &str = "ER0000.sl2.bak";
const DEBUG_BACKUP: &str = "ER0000.ad2.bak";
const COMPLETION_MARKER: &str = "ER0000.ad2.accord-complete";
const MARKER_VERSION: &str = "accord-debug-save-v1";
const SAVE_DIR_OVERRIDE: &str = "ACCORD_DEBUG_SAVE_DIR";
const INVALID_FILE_ATTRIBUTES: u32 = u32::MAX;
const FILE_ATTRIBUTE_REPARSE_POINT: u32 = 0x400;
const MOVEFILE_WRITE_THROUGH: u32 = 0x8;
const MAX_MARKER_BYTES: u64 = 4096;

#[link(name = "kernel32")]
unsafe extern "system" {
    fn GetFileAttributesW(filename: *const u16) -> u32;
    fn GetFileInformationByHandle(
        file: *mut c_void,
        information: *mut ByHandleFileInformation,
    ) -> i32;
    fn MoveFileExW(existing: *const u16, replacement: *const u16, flags: u32) -> i32;
}

#[repr(C)]
#[derive(Default)]
struct FileTime {
    low: u32,
    high: u32,
}

#[repr(C)]
#[derive(Default)]
struct ByHandleFileInformation {
    attributes: u32,
    creation_time: FileTime,
    last_access_time: FileTime,
    last_write_time: FileTime,
    volume_serial_number: u32,
    file_size_high: u32,
    file_size_low: u32,
    number_of_links: u32,
    file_index_high: u32,
    file_index_low: u32,
}

#[derive(Debug)]
pub struct IsolationReport {
    pub executable_version: String,
    pub executable_sha256: String,
    pub directory: PathBuf,
    pub normal_save: PathBuf,
    pub debug_save: PathBuf,
    pub cloned_save: bool,
    pub cloned_backup: bool,
    pub patch_offset: usize,
    pub patch_encoding: PatchEncoding,
    pub patch_section: String,
    pub patch_characteristics: u32,
    pub patch_context: String,
}

#[derive(Debug)]
pub struct InitializeError {
    pub message: String,
    pub patch_may_be_applied: bool,
}

impl InitializeError {
    fn before_patch(message: impl Into<String>) -> Self {
        Self {
            message: message.into(),
            patch_may_be_applied: false,
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum FileState {
    Missing,
    Present,
}

#[derive(Debug)]
struct Preparation {
    cloned_save: bool,
    cloned_backup: bool,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
struct FileIdentity {
    volume: u32,
    index: u64,
    links: u32,
}

#[derive(Clone, Debug)]
struct SavePaths {
    normal: PathBuf,
    debug: PathBuf,
    normal_backup: PathBuf,
    debug_backup: PathBuf,
    marker: PathBuf,
}

impl SavePaths {
    fn new(directory: &Path) -> Self {
        Self {
            normal: directory.join(NORMAL_SAVE),
            debug: directory.join(DEBUG_SAVE),
            normal_backup: directory.join(NORMAL_BACKUP),
            debug_backup: directory.join(DEBUG_BACKUP),
            marker: directory.join(COMPLETION_MARKER),
        }
    }

    fn all(&self) -> [PathBuf; 5] {
        [
            self.normal.clone(),
            self.debug.clone(),
            self.normal_backup.clone(),
            self.debug_backup.clone(),
            self.marker.clone(),
        ]
    }
}

fn wide_path(path: &Path) -> Vec<u16> {
    path.as_os_str()
        .encode_wide()
        .chain(std::iter::once(0))
        .collect()
}

fn is_reparse_point(path: &Path) -> Result<bool, String> {
    let wide = wide_path(path);
    let attributes = unsafe { GetFileAttributesW(wide.as_ptr()) };
    if attributes == INVALID_FILE_ATTRIBUTES {
        return Err(format!("GetFileAttributesW failed for {}", path.display()));
    }
    Ok(attributes & FILE_ATTRIBUTE_REPARSE_POINT != 0)
}

fn file_state(path: &Path) -> Result<FileState, String> {
    match fs::symlink_metadata(path) {
        Ok(metadata) => {
            if metadata.file_type().is_symlink()
                || is_reparse_point(path)?
                || !metadata.file_type().is_file()
            {
                Err(format!("refusing non-regular save path {}", path.display()))
            } else {
                Ok(FileState::Present)
            }
        }
        Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(FileState::Missing),
        Err(error) => Err(format!("cannot inspect {}: {error}", path.display())),
    }
}

fn directory_state(path: &Path) -> Result<FileState, String> {
    match fs::symlink_metadata(path) {
        Ok(metadata) => {
            if metadata.file_type().is_symlink()
                || is_reparse_point(path)?
                || !metadata.file_type().is_dir()
            {
                Err(format!(
                    "refusing non-regular save directory {}",
                    path.display()
                ))
            } else {
                Ok(FileState::Present)
            }
        }
        Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(FileState::Missing),
        Err(error) => Err(format!("cannot inspect {}: {error}", path.display())),
    }
}

fn file_identity(path: &Path) -> Result<FileIdentity, String> {
    let file =
        File::open(path).map_err(|error| format!("cannot open {}: {error}", path.display()))?;
    let mut information = ByHandleFileInformation::default();
    if unsafe { GetFileInformationByHandle(file.as_raw_handle(), &mut information) } == 0 {
        return Err(format!(
            "GetFileInformationByHandle failed for {}",
            path.display()
        ));
    }
    Ok(FileIdentity {
        volume: information.volume_serial_number,
        index: ((information.file_index_high as u64) << 32) | information.file_index_low as u64,
        links: information.number_of_links,
    })
}

fn ensure_unshared_files(paths: &[PathBuf]) -> Result<(), String> {
    let mut identities = HashMap::new();
    for path in paths {
        if file_state(path)? == FileState::Missing {
            continue;
        }
        let identity = file_identity(path)?;
        if identity.links != 1 {
            return Err(format!(
                "refusing save path with {} hardlinks: {}",
                identity.links,
                path.display()
            ));
        }
        let key = (identity.volume, identity.index);
        if let Some(other) = identities.insert(key, path.clone()) {
            return Err(format!(
                "refusing aliased save paths: {} and {}",
                other.display(),
                path.display()
            ));
        }
    }
    Ok(())
}

fn files_equal_handles(left: &mut File, right: &mut File) -> Result<bool, String> {
    if left.metadata().map_err(|error| error.to_string())?.len()
        != right.metadata().map_err(|error| error.to_string())?.len()
    {
        return Ok(false);
    }
    let mut left_buffer = [0u8; 128 * 1024];
    let mut right_buffer = [0u8; 128 * 1024];
    loop {
        let left_read = left
            .read(&mut left_buffer)
            .map_err(|error| error.to_string())?;
        let right_read = right
            .read(&mut right_buffer)
            .map_err(|error| error.to_string())?;
        if left_read != right_read || left_buffer[..left_read] != right_buffer[..right_read] {
            return Ok(false);
        }
        if left_read == 0 {
            return Ok(true);
        }
    }
}

fn temporary_path(destination: &Path) -> PathBuf {
    let nonce = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_nanos();
    let name = destination
        .file_name()
        .unwrap_or_default()
        .to_string_lossy();
    destination.with_file_name(format!(".{name}.accord-{}-{nonce}.tmp", std::process::id()))
}

fn remove_if_exists(path: &Path) -> Result<(), String> {
    match fs::remove_file(path) {
        Ok(()) => Ok(()),
        Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(()),
        Err(error) => Err(format!("cannot remove {}: {error}", path.display())),
    }
}

fn with_cleanup_error(path: &Path, error: String) -> String {
    match remove_if_exists(path) {
        Ok(()) => error,
        Err(cleanup) => format!("{error}; additionally {cleanup}"),
    }
}

fn copy_verified_temp(source: &Path, temporary: &Path) -> Result<(), String> {
    // Deny new sharing for the whole copy/compare operation. If another process
    // already has the source open inconsistently, acquisition fails closed.
    let mut input = OpenOptions::new()
        .read(true)
        .share_mode(0)
        .open(source)
        .map_err(|error| format!("cannot lock {}: {error}", source.display()))?;
    let mut output = OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(temporary)
        .map_err(|error| format!("cannot create {}: {error}", temporary.display()))?;
    let copy_result = (|| -> Result<(), String> {
        io::copy(&mut input, &mut output).map_err(|error| {
            format!(
                "cannot copy {} to {}: {error}",
                source.display(),
                temporary.display()
            )
        })?;
        output
            .flush()
            .and_then(|_| output.sync_all())
            .map_err(|error| format!("cannot flush {}: {error}", temporary.display()))
    })();
    drop(output);
    if let Err(error) = copy_result {
        return Err(with_cleanup_error(temporary, error));
    }

    let comparison = input
        .seek(SeekFrom::Start(0))
        .map_err(|error| error.to_string())
        .and_then(|_| File::open(temporary).map_err(|error| error.to_string()))
        .and_then(|mut copied| files_equal_handles(&mut input, &mut copied));
    match comparison {
        Ok(true) => Ok(()),
        Ok(false) => Err(with_cleanup_error(
            temporary,
            format!(
                "save clone verification failed for {} and {}",
                source.display(),
                temporary.display()
            ),
        )),
        Err(error) => Err(with_cleanup_error(temporary, error)),
    }
}

fn commit_temp(temporary: &Path, destination: &Path) -> Result<(), String> {
    let temporary_wide = wide_path(temporary);
    let destination_wide = wide_path(destination);
    if unsafe {
        MoveFileExW(
            temporary_wide.as_ptr(),
            destination_wide.as_ptr(),
            MOVEFILE_WRITE_THROUGH,
        )
    } == 0
    {
        return Err(format!(
            "atomic rename failed for {} -> {}; destination was not replaced",
            temporary.display(),
            destination.display()
        ));
    }
    Ok(())
}

fn valid_hash(value: &str) -> bool {
    value.len() == 64 && value.bytes().all(|byte| byte.is_ascii_hexdigit())
}

fn marker_field<'a>(line: &'a str, prefix: &str) -> Result<&'a str, String> {
    line.strip_prefix(prefix)
        .ok_or_else(|| format!("invalid completion-marker field: {line}"))
}

fn validate_marker(path: &Path) -> Result<(), String> {
    let bytes =
        fs::read(path).map_err(|error| format!("cannot read {}: {error}", path.display()))?;
    if bytes.len() as u64 > MAX_MARKER_BYTES {
        return Err(format!(
            "completion marker is too large: {}",
            path.display()
        ));
    }
    let text = std::str::from_utf8(&bytes)
        .map_err(|_| format!("completion marker is not UTF-8: {}", path.display()))?;
    let lines: Vec<_> = text.lines().collect();
    if lines.len() != 5 || lines[0] != MARKER_VERSION || !text.ends_with('\n') {
        return Err(format!("invalid completion marker: {}", path.display()));
    }
    let main_hash = marker_field(lines[1], "main_sha256=")?;
    let main_size = marker_field(lines[2], "main_size=")?;
    let backup_hash = marker_field(lines[3], "backup_sha256=")?;
    let backup_size = marker_field(lines[4], "backup_size=")?;
    if !valid_hash(main_hash) || main_size.parse::<u64>().is_err() {
        return Err(format!(
            "invalid main-save marker fields: {}",
            path.display()
        ));
    }
    let backup_valid = match (backup_hash, backup_size) {
        ("-", "-") => true,
        (hash, size) => valid_hash(hash) && size.parse::<u64>().is_ok(),
    };
    if !backup_valid {
        return Err(format!("invalid backup marker fields: {}", path.display()));
    }
    Ok(())
}

fn marker_content(debug: &Path, debug_backup: &Path) -> Result<String, String> {
    let main_hash =
        hash_file(debug).map_err(|error| format!("cannot hash {}: {error}", debug.display()))?;
    let main_size = fs::metadata(debug)
        .map_err(|error| error.to_string())?
        .len();
    let (backup_hash, backup_size) = if file_state(debug_backup)? == FileState::Present {
        (
            hex(&hash_file(debug_backup).map_err(|error| error.to_string())?),
            fs::metadata(debug_backup)
                .map_err(|error| error.to_string())?
                .len(),
        )
    } else {
        ("-".to_owned(), 0)
    };
    let backup_hash_field = if backup_hash == "-" {
        "-".to_owned()
    } else {
        backup_hash
    };
    let backup_size_field = if backup_hash_field == "-" {
        "-".to_owned()
    } else {
        backup_size.to_string()
    };
    Ok(format!(
        "{MARKER_VERSION}\nmain_sha256={}\nmain_size={main_size}\nbackup_sha256={backup_hash_field}\nbackup_size={backup_size_field}\n",
        hex(&main_hash)
    ))
}

fn write_marker_atomic(path: &Path, content: &str) -> Result<(), String> {
    let temporary = temporary_path(path);
    let result = (|| -> Result<(), String> {
        let mut output = OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(&temporary)
            .map_err(|error| format!("cannot create {}: {error}", temporary.display()))?;
        output
            .write_all(content.as_bytes())
            .and_then(|_| output.sync_all())
            .map_err(|error| format!("cannot write {}: {error}", temporary.display()))?;
        drop(output);
        if fs::read(&temporary).map_err(|error| error.to_string())? != content.as_bytes() {
            return Err(format!("marker readback mismatch: {}", temporary.display()));
        }
        commit_temp(&temporary, path)
    })();
    if let Err(error) = result {
        return Err(with_cleanup_error(&temporary, error));
    }
    Ok(())
}

fn prepare_save_directory(directory: &Path) -> Result<Preparation, String> {
    let paths = SavePaths::new(directory);
    let normal_state = file_state(&paths.normal)?;
    let debug_state = file_state(&paths.debug)?;
    let normal_backup_state = file_state(&paths.normal_backup)?;
    let debug_backup_state = file_state(&paths.debug_backup)?;
    let marker_state = file_state(&paths.marker)?;
    ensure_unshared_files(&paths.all())?;

    if marker_state == FileState::Present {
        if debug_state == FileState::Missing {
            return Err(format!(
                "completion marker exists without {}: {}",
                DEBUG_SAVE,
                paths.debug.display()
            ));
        }
        // The marker authenticates the initial clone only. Live debug saves and
        // their backups are expected to change after gameplay.
        validate_marker(&paths.marker)?;
        return Ok(Preparation {
            cloned_save: false,
            cloned_backup: false,
        });
    }
    if debug_state == FileState::Present || debug_backup_state == FileState::Present {
        return Err(format!(
            "unmarked or incomplete debug save in {}; refusing to trust it. Move the unmarked files aside after validating them manually",
            directory.display()
        ));
    }
    if normal_state == FileState::Missing {
        return Err(format!(
            "normal save is missing: {}",
            paths.normal.display()
        ));
    }

    let debug_temporary = temporary_path(&paths.debug);
    copy_verified_temp(&paths.normal, &debug_temporary)?;
    let mut backup_temporary = None;
    if normal_backup_state == FileState::Present {
        let temporary = temporary_path(&paths.debug_backup);
        if let Err(error) = copy_verified_temp(&paths.normal_backup, &temporary) {
            return Err(with_cleanup_error(&debug_temporary, error));
        }
        backup_temporary = Some(temporary);
    }

    let mut backup_committed = false;
    if let Some(temporary) = &backup_temporary {
        if let Err(error) = commit_temp(temporary, &paths.debug_backup) {
            let mut message = with_cleanup_error(&debug_temporary, error);
            if let Err(cleanup) = remove_if_exists(temporary) {
                message.push_str(&format!("; additionally {cleanup}"));
            }
            return Err(message);
        }
        backup_committed = true;
    }

    if let Err(error) = commit_temp(&debug_temporary, &paths.debug) {
        let mut message = with_cleanup_error(&debug_temporary, error);
        if backup_committed {
            if let Err(cleanup) = remove_if_exists(&paths.debug_backup) {
                message.push_str(&format!("; additionally {cleanup}"));
            }
        }
        if let Some(temporary) = &backup_temporary {
            if let Err(cleanup) = remove_if_exists(temporary) {
                message.push_str(&format!("; additionally {cleanup}"));
            }
        }
        return Err(message);
    }

    let content = marker_content(&paths.debug, &paths.debug_backup)?;
    write_marker_atomic(&paths.marker, &content)?;
    ensure_unshared_files(&paths.all())?;
    Ok(Preparation {
        cloned_save: true,
        cloned_backup: backup_committed,
    })
}

fn candidate_directory() -> Result<PathBuf, String> {
    let override_dir = env::var_os(SAVE_DIR_OVERRIDE).filter(|value| !value.is_empty()).ok_or_else(|| {
        format!("set {SAVE_DIR_OVERRIDE} to the absolute folder containing {NORMAL_SAVE} or {DEBUG_SAVE}")
    })?;
    let directory = PathBuf::from(override_dir);
    if !directory.is_absolute() {
        return Err(format!("{SAVE_DIR_OVERRIDE} must be an absolute path"));
    }
    if directory_state(&directory)? == FileState::Missing {
        return Err(format!(
            "save directory does not exist: {}",
            directory.display()
        ));
    }
    Ok(directory)
}

pub fn initialize() -> Result<IsolationReport, InitializeError> {
    let executable = verify_executable().map_err(InitializeError::before_patch)?;
    check_patch_site().map_err(|error| InitializeError {
        message: error.message,
        patch_may_be_applied: error.write_started,
    })?;
    let directory = candidate_directory().map_err(InitializeError::before_patch)?;
    let preparation = prepare_save_directory(&directory).map_err(InitializeError::before_patch)?;
    let PatchReport {
        offset: patch_offset,
        encoding: patch_encoding,
        section_name: patch_section,
        section_characteristics: patch_characteristics,
        surrounding_bytes: patch_context,
    } = patch_save_extension().map_err(|error| InitializeError {
        message: error.message,
        patch_may_be_applied: error.write_started,
    })?;
    let paths = SavePaths::new(&directory);
    Ok(IsolationReport {
        executable_version: executable.version,
        executable_sha256: executable.sha256,
        directory,
        normal_save: paths.normal,
        debug_save: paths.debug,
        cloned_save: preparation.cloned_save,
        cloned_backup: preparation.cloned_backup,
        patch_offset,
        patch_encoding,
        patch_section,
        patch_characteristics,
        patch_context,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn temp_directory(label: &str) -> PathBuf {
        let nonce = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let path = env::temp_dir().join(format!(
            "accord-debug-{label}-{}-{nonce}",
            std::process::id()
        ));
        fs::create_dir(&path).unwrap();
        path
    }

    #[test]
    fn initial_clone_is_marked_and_never_overwritten() {
        let directory = temp_directory("clone");
        let paths = SavePaths::new(&directory);
        fs::write(&paths.normal, b"normal-save").unwrap();
        fs::write(&paths.normal_backup, b"normal-backup").unwrap();

        let first = prepare_save_directory(&directory).unwrap();
        assert!(first.cloned_save);
        assert!(first.cloned_backup);
        assert_eq!(fs::read(&paths.normal).unwrap(), b"normal-save");
        assert_eq!(fs::read(&paths.debug).unwrap(), b"normal-save");
        assert_eq!(fs::read(&paths.debug_backup).unwrap(), b"normal-backup");
        validate_marker(&paths.marker).unwrap();
        assert_eq!(fs::read_dir(&directory).unwrap().count(), 5);

        fs::write(&paths.debug, b"debug-progress").unwrap();
        let second = prepare_save_directory(&directory).unwrap();
        assert!(!second.cloned_save);
        assert!(!second.cloned_backup);
        assert_eq!(fs::read(&paths.normal).unwrap(), b"normal-save");
        assert_eq!(fs::read(&paths.debug).unwrap(), b"debug-progress");

        fs::remove_dir_all(directory).unwrap();
    }

    #[test]
    fn unmarked_existing_debug_save_is_rejected() {
        let directory = temp_directory("unmarked");
        let paths = SavePaths::new(&directory);
        fs::write(&paths.normal, b"normal").unwrap();
        fs::write(&paths.debug, b"partial").unwrap();
        assert!(prepare_save_directory(&directory).is_err());
        assert_eq!(fs::read(&paths.debug).unwrap(), b"partial");
        fs::remove_dir_all(directory).unwrap();
    }

    #[test]
    fn marker_without_debug_save_is_rejected() {
        let directory = temp_directory("marker");
        let paths = SavePaths::new(&directory);
        fs::write(&paths.marker, b"bad").unwrap();
        assert!(prepare_save_directory(&directory).is_err());
        fs::remove_dir_all(directory).unwrap();
    }

    #[test]
    fn hardlinked_debug_save_is_rejected() {
        let directory = temp_directory("hardlink");
        let paths = SavePaths::new(&directory);
        fs::write(&paths.normal, b"normal").unwrap();
        fs::hard_link(&paths.normal, &paths.debug).unwrap();
        assert!(prepare_save_directory(&directory).is_err());
        fs::remove_dir_all(directory).unwrap();
    }

    #[test]
    fn atomic_commit_does_not_replace_an_existing_file() {
        let directory = temp_directory("commit");
        let temporary = directory.join("temporary");
        let destination = directory.join("destination");
        fs::write(&temporary, b"new").unwrap();
        fs::write(&destination, b"old").unwrap();
        assert!(commit_temp(&temporary, &destination).is_err());
        assert_eq!(fs::read(&destination).unwrap(), b"old");
        assert_eq!(fs::read(&temporary).unwrap(), b"new");
        fs::remove_dir_all(directory).unwrap();
    }
}
