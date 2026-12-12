//! Temporary worker placement for native NVIDIA preload on two unequal L3s.
//! An empty plan leaves all slots to the scheduler.

use std::ptr::null_mut;
use windows_sys::Win32::System::SystemInformation::{
    CACHE_RELATIONSHIP, CacheUnified, GROUP_AFFINITY, GetLogicalProcessorInformationEx,
    LOGICAL_PROCESSOR_RELATIONSHIP, PROCESSOR_RELATIONSHIP, RelationCache, RelationProcessorCore,
};
use windows_sys::Win32::System::Threading::{
    GetActiveProcessorGroupCount, GetCurrentProcess, GetCurrentThread, GetProcessAffinityMask,
    GetProcessDefaultCpuSets, GetThreadSelectedCpuSets, SetThreadAffinityMask,
};

#[derive(Clone, Copy)]
struct L3 {
    mask: usize,
    bytes: u32,
}

fn placement(caches: &[L3], cores: &[usize], process: usize, workers: usize) -> Vec<Option<usize>> {
    let [a, b] = caches else { return Vec::new() };
    if a.bytes == b.bytes
        || a.bytes == 0
        || b.bytes == 0
        || a.mask == 0
        || b.mask == 0
        || a.mask & b.mask != 0
        || a.mask | b.mask != process
    {
        return Vec::new();
    }
    let large = if a.bytes > b.bytes { a.mask } else { b.mask };
    let mut seen = 0;
    let mut cpus = Vec::with_capacity(cores.len());
    for &core in cores {
        if core == 0 || core & seen != 0 || (core & large != 0 && core & large != core) {
            return Vec::new();
        }
        seen |= core;
        // The lowest set bit picks one sibling even with non-adjacent SMT IDs.
        cpus.push(core & core.wrapping_neg());
    }
    // Only the small pool on the larger cache and the full 16-core pool
    // have placement data. Never partially constrain an oversubscribed pool.
    let large_cores = cpus.iter().filter(|&&m| m & large != 0).count();
    let small_pool = workers <= large_cores.min(8);
    let full_pool = workers == 16 && cores.len() == 16;
    if seen != process || !(small_pool || full_pool) {
        return Vec::new();
    }
    cpus.sort_unstable_by_key(|&m| (m & large == 0, m));
    cpus.into_iter().take(workers).map(Some).collect()
}

/// Reads one group-zero mask, rejecting records that span groups.
fn mask(count: u16, group: GROUP_AFFINITY) -> Option<usize> {
    (count == 1 && group.Group == 0).then_some(group.Mask)
}

fn topology(workers: usize) -> Option<Vec<Option<usize>>> {
    let (mut process, mut system, mut sets) = (0, 0, 0);
    // SAFETY: the current-process pseudo handle needs no close. Both masks
    // and the required ID count are writable, the zero-capacity query reads no IDs.
    unsafe {
        let handle = GetCurrentProcess();
        if GetActiveProcessorGroupCount() != 1
            || GetProcessAffinityMask(handle, &mut process, &mut system) == 0
            || process != system
            || GetProcessDefaultCpuSets(handle, null_mut(), 0, &mut sets) == 0
            || sets != 0
        {
            return None;
        }
    }
    let mut caches = Vec::new();
    let mut cores = Vec::new();
    records(RelationCache, |payload| {
        if size_of_val(payload) < size_of::<CACHE_RELATIONSHIP>() {
            return None;
        }
        // SAFETY: records checked RelationCache and the payload contains the
        // fixed prefix including the first group mask, whose bits are all valid.
        let cache = unsafe {
            payload
                .as_ptr()
                .cast::<CACHE_RELATIONSHIP>()
                .read_unaligned()
        };
        if cache.Level > 3 || (cache.Level == 3 && cache.Type != CacheUnified) {
            return None;
        }
        if cache.Level == 3 {
            // SAFETY: GroupMask is the first entry of the cache's group array.
            let group = unsafe { cache.Anonymous.GroupMask };
            caches.push(L3 {
                mask: mask(cache.GroupCount, group)?,
                bytes: cache.CacheSize,
            });
        }
        Some(())
    })?;
    records(RelationProcessorCore, |payload| {
        if size_of_val(payload) < size_of::<PROCESSOR_RELATIONSHIP>() {
            return None;
        }
        // SAFETY: the checked core record covers the first group mask and
        // all bit patterns of PROCESSOR_RELATIONSHIP are valid.
        let core = unsafe {
            payload
                .as_ptr()
                .cast::<PROCESSOR_RELATIONSHIP>()
                .read_unaligned()
        };
        cores.push(mask(core.GroupCount, core.GroupMask[0])?);
        Some(())
    })?;
    Some(placement(&caches, &cores, process, workers))
}

// The x64 records have variable lengths. A core can be shorter than the
// full SYSTEM_LOGICAL_PROCESSOR_INFORMATION_EX union.
fn records(
    kind: LOGICAL_PROCESSOR_RELATIONSHIP,
    mut visit: impl FnMut(&[u64]) -> Option<()>,
) -> Option<()> {
    let mut len = 0;
    // SAFETY: null with zero length asks only for the required byte count.
    unsafe { GetLogicalProcessorInformationEx(kind, null_mut(), &mut len) };
    if len == 0 {
        return None;
    }
    let mut storage = vec![0u64; (len as usize).div_ceil(8)];
    // SAFETY: the u64 buffer has x64 alignment and at least len writable bytes.
    if unsafe { GetLogicalProcessorInformationEx(kind, storage.as_mut_ptr().cast(), &mut len) } == 0
        || !len.is_multiple_of(8)
    {
        return None;
    }
    let mut words = storage.get(..len as usize / 8)?;
    while let Some(&header) = words.first() {
        // Little-endian Relationship and Size are two 32-bit fields.
        let size = (header >> 32) as usize;
        if header as i32 != kind || size < 8 || !size.is_multiple_of(8) {
            return None;
        }
        let (entry, rest) = words.split_at_checked(size / 8)?;
        visit(&entry[1..])?;
        words = rest;
    }
    Some(())
}

/// Computes placement once for the startup pool, before spawning any workers.
pub(super) fn plan(workers: usize) -> Vec<Option<usize>> {
    if crate::host::on_wine() || !crate::host::host().is_some_and(|h| h.is_discrete_nvidia()) {
        return Vec::new();
    }
    // Respect explicit opt-outs from the host's fast-core placement.
    let mode = larp_core::switch::word("LARP_CORES", &["fast", "ccd", "title", "free"]);
    if matches!(mode, Some("free" | "title")) {
        return Vec::new();
    }
    topology(workers).unwrap_or_default()
}

/// Checks the newly spawned worker's own CPU sets before taking work.
pub(super) fn unrestricted_thread() -> bool {
    let mut sets = 0;
    // SAFETY: current-thread pseudo handle and a writable count for a zero-capacity query.
    unsafe {
        GetThreadSelectedCpuSets(GetCurrentThread(), null_mut(), 0, &mut sets) != 0 && sets == 0
    }
}

struct AffinityGuard<F: Fn(usize) -> usize> {
    set: F,
    previous: usize,
}

impl<F: Fn(usize) -> usize> Drop for AffinityGuard<F> {
    fn drop(&mut self) {
        (self.set)(self.previous);
    }
}

fn enter(cpu: usize, warming: bool, asked: u64, set: impl Fn(usize) -> usize) -> Option<impl Drop> {
    if !warming || asked != u64::MAX {
        return None;
    }
    let previous = set(cpu);
    if previous == 0 {
        return None;
    }
    Some(AffinityGuard { set, previous })
}

/// Pins just the current background compile. Capturing the raw pseudo handle
/// keeps the guard on this thread, including when the compile unwinds.
pub(super) fn pin(cpu: usize, warming: bool, asked: u64) -> Option<impl Drop> {
    // SAFETY: this pseudo handle is valid on the calling thread and needs no close.
    let thread = unsafe { GetCurrentThread() };
    enter(cpu, warming, asked, move |mask| {
        // SAFETY: thread is the calling worker and no pointers are passed for the mask.
        unsafe { SetThreadAffinityMask(thread, mask) }
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::cell::Cell;

    const LARGE: L3 = L3 {
        mask: 0xffff,
        bytes: 96 << 20,
    };
    const SMALL: L3 = L3 {
        mask: 0xffff_0000,
        bytes: 32 << 20,
    };
    const ALL: usize = 0xffff_ffff;

    #[test]
    fn both_cache_orders_and_both_chiplet_layouts_use_one_sibling_per_core() {
        let cores: Vec<_> = (0..16).rev().map(|i| 3usize << (2 * i)).collect();
        let low = [1, 4, 16, 64, 256, 1024, 4096, 16384].map(Some);
        let high = low.map(|m| m.map(|cpu| cpu << 16));
        for (big, little, first, second) in [
            (LARGE, SMALL, low, high),
            (
                L3 {
                    mask: SMALL.mask,
                    ..LARGE
                },
                L3 {
                    mask: LARGE.mask,
                    ..SMALL
                },
                high,
                low,
            ),
        ] {
            for pair in [[big, little], [little, big]] {
                assert_eq!(placement(&pair, &cores, ALL, 8), first);
                assert_eq!(placement(&pair, &cores, ALL, 16), [first, second].concat());
            }
        }
        // SMT IDs do not have to be adjacent.
        let scattered: Vec<_> = (0..8)
            .flat_map(|i| [0x101usize << i, 0x1010000usize << i])
            .collect();
        assert_eq!(
            placement(&[LARGE, SMALL], &scattered, ALL, 3),
            [Some(1), Some(2), Some(4)]
        );
    }

    #[test]
    fn uniform_restricted_or_ambiguous_topology_leaves_the_whole_pool_free() {
        let cores: Vec<_> = (0..16).map(|i| 3usize << (2 * i)).collect();
        let pair = [LARGE, SMALL];
        assert_eq!(placement(&pair, &cores, ALL, 1), [Some(1)]);
        for caches in [
            &[
                LARGE,
                L3 {
                    bytes: LARGE.bytes,
                    ..SMALL
                },
            ][..],
            &[LARGE, L3 { bytes: 0, ..SMALL }],
            &[
                LARGE,
                L3 {
                    mask: SMALL.mask | 1,
                    ..SMALL
                },
            ],
            &[
                LARGE,
                L3 {
                    mask: SMALL.mask & !(1 << 16),
                    ..SMALL
                },
            ],
            &[LARGE],
            &[LARGE, SMALL, SMALL],
        ] {
            assert!(placement(caches, &cores, ALL, 1).is_empty());
        }
        assert!(placement(&pair, &cores, ALL ^ 1, 1).is_empty());
        assert!(placement(&pair, &cores[..15], ALL, 1).is_empty());
        assert!(placement(&pair, &[ALL], ALL, 1).is_empty());
        assert!(placement(&pair, &[LARGE.mask, SMALL.mask, 1], ALL, 1).is_empty());
        for workers in [9, 12, 17, 24] {
            assert!(placement(&pair, &cores, ALL, workers).is_empty());
        }
    }

    #[test]
    fn only_a_single_group_zero_record_is_usable() {
        let mut group = GROUP_AFFINITY {
            Mask: 3,
            ..Default::default()
        };
        assert_eq!(mask(1, group), Some(3));
        assert_eq!(mask(2, group), None);
        group.Group = 1;
        assert_eq!(mask(1, group), None);
    }

    #[test]
    fn restored_after_normal_exit_early_return_and_unwind() {
        let current = Cell::new(0x55);
        let work = |fail| -> Result<(), ()> {
            let _guard = enter(4, true, u64::MAX, |m| current.replace(m)).unwrap();
            assert_eq!(current.get(), 4);
            if fail {
                return Err(());
            }
            Ok(())
        };
        assert_eq!(work(false), Ok(()));
        assert_eq!(current.get(), 0x55);
        assert_eq!(work(true), Err(()));
        assert_eq!(current.get(), 0x55);
        let result = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
            let _guard = enter(4, true, u64::MAX, |m| current.replace(m)).unwrap();
            panic!("compile unwound");
        }));
        assert!(result.is_err());
        assert_eq!(current.get(), 0x55);
    }

    #[test]
    fn no_calls_for_draws_or_after_warmup_and_no_restore_on_failure() {
        let calls = Cell::new(0);
        let fail = |mask| {
            assert_eq!(mask, 4);
            calls.set(calls.get() + 1);
            0
        };
        assert!(enter(4, true, 0, fail).is_none());
        assert!(enter(4, false, u64::MAX, fail).is_none());
        assert_eq!(calls.get(), 0);
        assert!(enter(4, true, u64::MAX, fail).is_none());
        assert_eq!(calls.get(), 1);
    }
}
