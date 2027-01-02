use std::{
    env,
    ffi::c_void,
    mem::size_of,
    os::windows::ffi::OsStrExt,
    ptr::{null, null_mut},
};

use crate::sha256::{hash_file, hex};

const EXPECTED_EXECUTABLE_SHA256: &str =
    "f9118fea2cfd8fa3901e8060bfadb1552cb2471771ded8a5b662c4e298ffb328";
const EXPECTED_PATCH_RVA: usize = 0x3200830;
const EXPECTED_SECTION_NAME: &str = ".rdata";
const EXPECTED_SECTION_CHARACTERISTICS: u32 = 0x4000_0040;
const EXPECTED_BEFORE_32: &[u8] = &[
    0x30, 0x00, 0x3a, 0x00, 0x31, 0x00, 0x37, 0x00, 0x3a, 0x00, 0x30, 0x00, 0x38, 0x00, 0x29, 0x00,
    0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
];
const EXPECTED_OLD_LITERAL: &[u8] = &[0x2e, 0x00, 0x73, 0x00, 0x6c, 0x00, 0x32, 0x00, 0x00, 0x00];
const EXPECTED_NEW_LITERAL: &[u8] = &[0x2e, 0x00, 0x61, 0x00, 0x64, 0x00, 0x32, 0x00, 0x00, 0x00];
const EXPECTED_SUFFIX_16: &[u8] = &[
    0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x22, 0x05, 0x93, 0x19, 0x04, 0x00, 0x00, 0x00, 0x90, 0x0a,
];
const MAX_IMAGE_BYTES: usize = 0x2000_0000;
const MAX_SECTIONS: usize = 96;
const PAGE_EXECUTE_READWRITE: u32 = 0x40;

#[link(name = "kernel32")]
unsafe extern "system" {
    fn GetCurrentProcess() -> *mut c_void;
    fn GetModuleHandleW(module_name: *const u16) -> *mut c_void;
    fn ReadProcessMemory(
        process: *mut c_void,
        address: *const c_void,
        buffer: *mut c_void,
        size: usize,
        bytes_read: *mut usize,
    ) -> i32;
    fn VirtualProtect(
        address: *mut c_void,
        size: usize,
        new_protect: u32,
        old_protect: *mut u32,
    ) -> i32;
    fn FlushInstructionCache(process: *mut c_void, address: *const c_void, size: usize) -> i32;
}

#[link(name = "version")]
unsafe extern "system" {
    fn GetFileVersionInfoSizeW(filename: *const u16, handle: *mut u32) -> u32;
    fn GetFileVersionInfoW(
        filename: *const u16,
        handle: u32,
        length: u32,
        data: *mut c_void,
    ) -> i32;
    fn VerQueryValueW(
        block: *const c_void,
        sub_block: *const u16,
        buffer: *mut *mut c_void,
        value_length: *mut u32,
    ) -> i32;
}

#[repr(C)]
struct VsFixedFileInfo {
    signature: u32,
    struct_version: u32,
    file_version_ms: u32,
    file_version_ls: u32,
    product_version_ms: u32,
    product_version_ls: u32,
    file_flags_mask: u32,
    file_flags: u32,
    file_os: u32,
    file_type: u32,
    file_subtype: u32,
    file_date_ms: u32,
    file_date_ls: u32,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum PatchEncoding {
    Utf16Le,
}

#[derive(Debug)]
pub struct ExecutableReport {
    pub version: String,
    pub sha256: String,
}

#[derive(Debug)]
pub struct PatchReport {
    pub offset: usize,
    pub encoding: PatchEncoding,
    pub section_name: String,
    pub section_characteristics: u32,
    pub surrounding_bytes: String,
}

#[derive(Debug)]
pub struct PatchFailure {
    pub message: String,
    pub write_started: bool,
}

impl PatchFailure {
    fn before_write(message: impl Into<String>) -> Self {
        Self {
            message: message.into(),
            write_started: false,
        }
    }

    fn after_write(message: impl Into<String>) -> Self {
        Self {
            message: message.into(),
            write_started: true,
        }
    }
}

#[derive(Clone, Copy, Debug)]
struct Section {
    virtual_address: usize,
    virtual_size: usize,
    name: [u8; 8],
    characteristics: u32,
}

impl Section {
    fn name_string(&self) -> String {
        let length = self
            .name
            .iter()
            .position(|byte| *byte == 0)
            .unwrap_or(self.name.len());
        String::from_utf8_lossy(&self.name[..length]).into_owned()
    }

    fn contains(&self, start: usize, length: usize) -> bool {
        start >= self.virtual_address
            && start + length >= start
            && start + length <= self.virtual_address + self.virtual_size
    }
}

fn read_memory(address: usize, output: &mut [u8]) -> Result<(), String> {
    if address < 0x1000 || output.is_empty() {
        return Err("invalid memory read".to_owned());
    }
    let mut bytes_read = 0usize;
    let result = unsafe {
        ReadProcessMemory(
            GetCurrentProcess(),
            address as *const c_void,
            output.as_mut_ptr().cast::<c_void>(),
            output.len(),
            &mut bytes_read,
        )
    };
    if result == 0 || bytes_read != output.len() {
        return Err(format!(
            "memory read failed at {address:#x}: result={result} bytes={bytes_read}/{}",
            output.len()
        ));
    }
    Ok(())
}

fn read_u16(address: usize) -> Result<u16, String> {
    let mut bytes = [0u8; 2];
    read_memory(address, &mut bytes)?;
    Ok(u16::from_le_bytes(bytes))
}

fn read_u32(address: usize) -> Result<u32, String> {
    let mut bytes = [0u8; 4];
    read_memory(address, &mut bytes)?;
    Ok(u32::from_le_bytes(bytes))
}

fn u32_at(bytes: &[u8], offset: usize) -> u32 {
    u32::from_le_bytes(bytes[offset..offset + 4].try_into().unwrap())
}

fn add(address: usize, offset: usize) -> Result<usize, String> {
    address
        .checked_add(offset)
        .ok_or_else(|| "address overflow".to_owned())
}

fn version_parts(ms: u32, ls: u32) -> [u16; 4] {
    [(ms >> 16) as u16, ms as u16, (ls >> 16) as u16, ls as u16]
}

fn format_version(parts: [u16; 4]) -> String {
    format!("{}.{}.{}.{}", parts[0], parts[1], parts[2], parts[3])
}

fn verify_executable_version() -> Result<String, String> {
    let path = env::current_exe().map_err(|error| format!("current executable: {error}"))?;
    let path_wide: Vec<u16> = path
        .as_os_str()
        .encode_wide()
        .chain(std::iter::once(0))
        .collect();

    unsafe {
        let size = GetFileVersionInfoSizeW(path_wide.as_ptr(), null_mut());
        if size == 0 {
            return Err("GetFileVersionInfoSizeW failed".to_owned());
        }
        let mut storage = vec![0u32; (size as usize).div_ceil(size_of::<u32>())];
        if GetFileVersionInfoW(
            path_wide.as_ptr(),
            0,
            size,
            storage.as_mut_ptr().cast::<c_void>(),
        ) == 0
        {
            return Err("GetFileVersionInfoW failed".to_owned());
        }

        let root = [b'\\' as u16, 0];
        let mut value = null_mut();
        let mut value_length = 0u32;
        if VerQueryValueW(
            storage.as_ptr().cast::<c_void>(),
            root.as_ptr(),
            &mut value,
            &mut value_length,
        ) == 0
            || value.is_null()
            || (value_length as usize) < size_of::<VsFixedFileInfo>()
        {
            return Err("VerQueryValueW did not return VS_FIXEDFILEINFO".to_owned());
        }
        let info = &*value.cast::<VsFixedFileInfo>();
        if info.signature != 0xfeef_04bd {
            return Err(format!(
                "invalid VS_FIXEDFILEINFO signature {:#x}",
                info.signature
            ));
        }
        let product = version_parts(info.product_version_ms, info.product_version_ls);
        let file = version_parts(info.file_version_ms, info.file_version_ls);
        if product != [2, 7, 2, 0] || file != [2, 7, 2, 0] {
            return Err(format!(
                "unsupported executable versions: product={} file={}; debug save isolation requires both to be 2.7.2.0",
                format_version(product),
                format_version(file)
            ));
        }
        Ok(format!(
            "{} (file version {})",
            format_version(product),
            format_version(file)
        ))
    }
}

pub fn verify_executable() -> Result<ExecutableReport, String> {
    let version = verify_executable_version()?;
    let path = env::current_exe().map_err(|error| format!("current executable: {error}"))?;
    let digest =
        hash_file(&path).map_err(|error| format!("cannot hash {}: {error}", path.display()))?;
    let sha256 = hex(&digest);
    if sha256 != EXPECTED_EXECUTABLE_SHA256 {
        return Err(format!(
            "executable SHA-256 mismatch: expected {EXPECTED_EXECUTABLE_SHA256}, got {sha256}"
        ));
    }
    Ok(ExecutableReport { version, sha256 })
}

fn image_sections() -> Result<(usize, Vec<Section>), String> {
    let base = unsafe { GetModuleHandleW(null()) } as usize;
    if base == 0 {
        return Err("GetModuleHandleW returned null".to_owned());
    }
    let pe_offset = read_u32(add(base, 0x3c)?)? as usize;
    if !(0x40..=0x10_0000).contains(&pe_offset) {
        return Err(format!("implausible PE header offset {pe_offset:#x}"));
    }
    let nt = add(base, pe_offset)?;
    let mut signature = [0u8; 4];
    read_memory(nt, &mut signature)?;
    if &signature != b"PE\0\0" {
        return Err("invalid PE signature".to_owned());
    }
    let section_count = read_u16(add(nt, 6)?)? as usize;
    let optional_size = read_u16(add(nt, 20)?)? as usize;
    let optional_magic = read_u16(add(nt, 24)?)?;
    let image_size = read_u32(add(nt, 80)?)? as usize;
    if optional_magic != 0x20b {
        return Err(format!(
            "unexpected optional-header magic {optional_magic:#x}"
        ));
    }
    if section_count == 0 || section_count > MAX_SECTIONS || optional_size < 64 {
        return Err(format!(
            "invalid PE layout sections={section_count} optional_size={optional_size}"
        ));
    }
    if !(0x10000..=MAX_IMAGE_BYTES).contains(&image_size) {
        return Err(format!("implausible PE image size {image_size:#x}"));
    }

    let table = add(add(nt, 24)?, optional_size)?;
    let mut sections = Vec::with_capacity(section_count);
    for index in 0..section_count {
        let mut header = [0u8; 40];
        read_memory(add(table, index * 40)?, &mut header)?;
        let mut name = [0u8; 8];
        name.copy_from_slice(&header[..8]);
        let virtual_size = u32_at(&header, 8) as usize;
        let virtual_address = u32_at(&header, 12) as usize;
        let characteristics = u32_at(&header, 36);
        if virtual_size == 0 {
            continue;
        }
        if virtual_address >= image_size {
            return Err(format!("section {index} lies outside the image"));
        }
        sections.push(Section {
            virtual_address,
            virtual_size: virtual_size.min(image_size - virtual_address),
            name,
            characteristics,
        });
    }
    Ok((base, sections))
}

fn restore_pages(pages: &[(usize, u32)]) -> Result<(), String> {
    let mut first_error = None;
    for (page, protection) in pages.iter().rev() {
        let mut ignored = 0u32;
        if unsafe { VirtualProtect(*page as *mut c_void, 0x1000, *protection, &mut ignored) } == 0
            && first_error.is_none()
        {
            first_error = Some(format!("failed to restore protection at {page:#x}"));
        }
    }
    match first_error {
        Some(error) => Err(error),
        None => Ok(()),
    }
}

fn write_patched_bytes(
    address: usize,
    expected: &[u8],
    replacement: &[u8],
) -> Result<(), PatchFailure> {
    if expected.len() != replacement.len() {
        return Err(PatchFailure::before_write(
            "internal error: save extension replacement length changed",
        ));
    }
    let mut current = vec![0u8; expected.len()];
    read_memory(address, &mut current).map_err(PatchFailure::before_write)?;
    if current != expected {
        return Err(PatchFailure::before_write(format!(
            "save extension changed before it could be patched at {address:#x}"
        )));
    }

    let first_page = address & !0xfff;
    let last_page = (address + replacement.len() - 1) & !0xfff;
    let mut pages = Vec::new();
    for page in (first_page..=last_page).step_by(0x1000) {
        let mut old_protect = 0u32;
        if unsafe {
            VirtualProtect(
                page as *mut c_void,
                0x1000,
                PAGE_EXECUTE_READWRITE,
                &mut old_protect,
            )
        } == 0
        {
            let restore_error = restore_pages(&pages).err();
            return Err(PatchFailure::before_write(format!(
                "VirtualProtect failed at {page:#x}; prior pages restored={}",
                restore_error.is_none()
            )));
        }
        pages.push((page, old_protect));
    }

    unsafe {
        std::ptr::copy_nonoverlapping(replacement.as_ptr(), address as *mut u8, replacement.len());
    }
    let restore_result = restore_pages(&pages);
    unsafe {
        FlushInstructionCache(
            GetCurrentProcess(),
            address as *const c_void,
            replacement.len(),
        );
    }
    if let Err(error) = restore_result {
        return Err(PatchFailure::after_write(error));
    }

    let mut readback = vec![0u8; replacement.len()];
    read_memory(address, &mut readback).map_err(PatchFailure::after_write)?;
    if readback != replacement {
        return Err(PatchFailure::after_write(format!(
            "save-extension readback mismatch at {address:#x}"
        )));
    }
    Ok(())
}

fn validate_patch_site(
    base: usize,
    sections: &[Section],
) -> Result<(Section, String), PatchFailure> {
    let context_start = EXPECTED_PATCH_RVA - EXPECTED_BEFORE_32.len();
    let context_end = EXPECTED_PATCH_RVA + EXPECTED_OLD_LITERAL.len() + EXPECTED_SUFFIX_16.len();
    let matching: Vec<_> = sections
        .iter()
        .copied()
        .filter(|section| section.contains(context_start, context_end - context_start))
        .collect();
    if matching.len() != 1 {
        return Err(PatchFailure::before_write(format!(
            "expected one section for pinned save literal, found {}",
            matching.len()
        )));
    }
    let section = matching[0];
    let section_name = section.name_string();
    if section_name != EXPECTED_SECTION_NAME
        || section.characteristics != EXPECTED_SECTION_CHARACTERISTICS
    {
        return Err(PatchFailure::before_write(format!(
            "pinned literal section mismatch: section={section_name} characteristics={:#x}",
            section.characteristics
        )));
    }

    let mut before = vec![0u8; EXPECTED_BEFORE_32.len()];
    let mut literal = vec![0u8; EXPECTED_OLD_LITERAL.len()];
    let mut suffix = vec![0u8; EXPECTED_SUFFIX_16.len()];
    read_memory(
        add(base, context_start).map_err(PatchFailure::before_write)?,
        &mut before,
    )
    .map_err(PatchFailure::before_write)?;
    read_memory(
        add(base, EXPECTED_PATCH_RVA).map_err(PatchFailure::before_write)?,
        &mut literal,
    )
    .map_err(PatchFailure::before_write)?;
    read_memory(
        add(base, EXPECTED_PATCH_RVA + EXPECTED_OLD_LITERAL.len())
            .map_err(PatchFailure::before_write)?,
        &mut suffix,
    )
    .map_err(PatchFailure::before_write)?;
    if before != EXPECTED_BEFORE_32
        || literal != EXPECTED_OLD_LITERAL
        || suffix != EXPECTED_SUFFIX_16
    {
        return Err(PatchFailure::before_write(
            "pinned save-literal context mismatch; refusing to patch",
        ));
    }
    let context = [before, literal, suffix].concat();
    Ok((section, hex(&context)))
}

fn validated_patch_site() -> Result<(usize, PatchReport), PatchFailure> {
    let (base, sections) = image_sections().map_err(PatchFailure::before_write)?;
    let (section, surrounding_bytes) = validate_patch_site(base, &sections)?;
    Ok((
        base,
        PatchReport {
            offset: EXPECTED_PATCH_RVA,
            encoding: PatchEncoding::Utf16Le,
            section_name: section.name_string(),
            section_characteristics: section.characteristics,
            surrounding_bytes,
        },
    ))
}

pub fn check_patch_site() -> Result<PatchReport, PatchFailure> {
    validated_patch_site().map(|(_, report)| report)
}

pub fn patch_save_extension() -> Result<PatchReport, PatchFailure> {
    let (base, report) = validated_patch_site()?;
    let address = add(base, EXPECTED_PATCH_RVA).map_err(PatchFailure::before_write)?;
    write_patched_bytes(address, EXPECTED_OLD_LITERAL, EXPECTED_NEW_LITERAL)?;
    Ok(report)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn version_parts_use_windows_fixed_file_info_order() {
        assert_eq!(version_parts(0x0002_0007, 0x0002_0000), [2, 7, 2, 0]);
        assert_eq!(format_version([2, 7, 2, 0]), "2.7.2.0");
    }

    #[test]
    fn pinned_constants_match_the_approved_scan() {
        assert_eq!(EXPECTED_OLD_LITERAL.len(), EXPECTED_NEW_LITERAL.len());
        assert_eq!(EXPECTED_OLD_LITERAL.len(), 10);
        assert_eq!(EXPECTED_BEFORE_32.len(), 32);
        assert_eq!(EXPECTED_SUFFIX_16.len(), 16);
        let context = [EXPECTED_BEFORE_32, EXPECTED_OLD_LITERAL, EXPECTED_SUFFIX_16].concat();
        assert_eq!(
            hex(&context),
            "30003a00310037003a00300038002900000000000000000000000000000000002e0073006c00320000000000000000002205931904000000900a"
        );
    }

    #[test]
    fn current_process_pe_layout_is_readable() {
        let (base, sections) = image_sections().unwrap();
        assert!(base >= 0x1000);
        assert!(!sections.is_empty());
        assert!(sections.iter().all(|section| section.virtual_size > 0));
    }
}
