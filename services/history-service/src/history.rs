//! The rules of parking history, with no database, broker or clock: the row that exists now plus an event gives the change.

use time::{Duration, OffsetDateTime};

/// The vehicle holding a slot. Track ids restart, so a track means nothing without its camera.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Holder {
    pub camera_id: String,
    pub track_id: i32,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct OpenSession {
    pub id: i32,
    pub slot_id: String,
    pub holder: Holder,
    /// When this holder was announced: the entry, or the latest handover.
    pub holder_since: OffsetDateTime,
}

/// The latest finished session of a slot.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct LastSession {
    pub holder: Holder,
    pub entry: OffsetDateTime,
    pub exit: OffsetDateTime,
}

#[derive(Debug, PartialEq, Eq)]
pub enum OnOccupied {
    Open,
    /// The slot changed cameras, or its camera gave the car a new track id: one stay, new holder.
    HandOver(i32),
    Ignore,
}

pub fn on_occupied(open: Option<&OpenSession>, last: Option<&LastSession>, holder: &Holder, at: OffsetDateTime) -> OnOccupied {
    if let Some(open) = open {
        // An event older than the current holder is a late copy: it must not hand the slot back.
        return if at > open.holder_since && *holder != open.holder { OnOccupied::HandOver(open.id) } else { OnOccupied::Ignore };
    }
    let Some(last) = last else { return OnOccupied::Open };
    let already_recorded = last.holder == *holder && last.entry == at;
    if at < last.exit || already_recorded { OnOccupied::Ignore } else { OnOccupied::Open }
}

/// Does a `free` that names the leaving vehicle end this session?
pub fn free_ends(open: &OpenSession, leaving: &Holder, at: OffsetDateTime) -> bool {
    // At the very moment of the latest change, only the holder itself can have left: any other name is a late copy.
    at > open.holder_since || (at == open.holder_since && *leaving == open.holder)
}

/// A slot as a snapshot lists it.
#[derive(Debug, Clone)]
pub struct ListedSlot {
    pub slot_id: String,
    pub occupied: bool,
    pub updated: OffsetDateTime,
}

/// When a snapshot shows that this session has ended: its `free` was lost, or its slot was taken off the map.
pub fn snapshot_ends(open: &OpenSession, listed: Option<&ListedSlot>, snapshot_at: OffsetDateTime) -> Option<OffsetDateTime> {
    let end = match listed {
        Some(slot) if slot.occupied => return None,
        Some(slot) => slot.updated,
        None => snapshot_at,
    };
    (end > open.holder_since).then_some(end)
}

/// A plate belongs to a holder only if it was read near the time the holder was announced: track ids are reused.
pub fn plate_applies(seen_at: OffsetDateTime, holder_since: OffsetDateTime, window: Duration) -> bool {
    (seen_at - holder_since).abs() <= window
}

#[cfg(test)]
mod tests {
    use super::*;

    fn at(seconds: i64) -> OffsetDateTime {
        OffsetDateTime::from_unix_timestamp(1_800_000_000 + seconds).unwrap()
    }

    fn holder(camera: &str, track_id: i32) -> Holder {
        Holder { camera_id: camera.into(), track_id }
    }

    fn open_since(seconds: i64) -> OpenSession {
        OpenSession { id: 7, slot_id: "A1".into(), holder: holder("cam-1", 5), holder_since: at(seconds) }
    }

    fn last(entry: i64, exit: i64) -> LastSession {
        LastSession { holder: holder("cam-1", 5), entry: at(entry), exit: at(exit) }
    }

    #[test]
    fn a_slot_with_no_history_opens_a_session() {
        assert_eq!(on_occupied(None, None, &holder("cam-1", 5), at(0)), OnOccupied::Open);
    }

    #[test]
    fn another_camera_or_track_takes_the_open_session_over() {
        let open = open_since(0);
        assert_eq!(on_occupied(Some(&open), None, &holder("cam-2", 5), at(10)), OnOccupied::HandOver(7));
        assert_eq!(on_occupied(Some(&open), None, &holder("cam-1", 6), at(10)), OnOccupied::HandOver(7));
    }

    #[test]
    fn a_late_copy_does_not_hand_the_slot_back() {
        let open = open_since(10);
        assert_eq!(on_occupied(Some(&open), None, &holder("cam-2", 9), at(9)), OnOccupied::Ignore);
        assert_eq!(on_occupied(Some(&open), None, &holder("cam-2", 9), at(10)), OnOccupied::Ignore);
    }

    #[test]
    fn an_occupied_from_before_the_last_exit_does_not_reopen() {
        assert_eq!(on_occupied(None, Some(&last(0, 60)), &holder("cam-1", 5), at(0)), OnOccupied::Ignore);
        assert_eq!(on_occupied(None, Some(&last(0, 60)), &holder("cam-1", 6), at(59)), OnOccupied::Ignore);
    }

    #[test]
    fn a_new_car_may_arrive_at_the_moment_the_last_one_left() {
        assert_eq!(on_occupied(None, Some(&last(0, 60)), &holder("cam-1", 6), at(60)), OnOccupied::Open);
    }

    #[test]
    fn a_stay_of_no_length_is_recorded_once() {
        assert_eq!(on_occupied(None, Some(&last(60, 60)), &holder("cam-1", 5), at(60)), OnOccupied::Ignore);
        assert_eq!(on_occupied(None, Some(&last(60, 60)), &holder("cam-1", 6), at(60)), OnOccupied::Open);
    }

    #[test]
    fn only_a_free_after_the_latest_change_ends_the_session() {
        let open = open_since(10);
        assert!(free_ends(&open, &holder("cam-1", 5), at(11)));
        assert!(!free_ends(&open, &holder("cam-1", 5), at(9)));
        assert!(free_ends(&open, &holder("cam-1", 5), at(10)));
        assert!(!free_ends(&open, &holder("cam-1", 4), at(10)));
    }

    #[test]
    fn a_snapshot_ends_a_session_whose_free_was_lost() {
        let open = open_since(10);
        let slot = |occupied, updated| ListedSlot { slot_id: "A1".into(), occupied, updated: at(updated) };
        assert_eq!(snapshot_ends(&open, Some(&slot(false, 20)), at(60)), Some(at(20)));
        assert_eq!(snapshot_ends(&open, Some(&slot(false, 10)), at(60)), None);
        assert_eq!(snapshot_ends(&open, Some(&slot(true, 20)), at(60)), None);
    }

    #[test]
    fn a_snapshot_ends_the_session_of_a_slot_taken_off_the_map() {
        assert_eq!(snapshot_ends(&open_since(10), None, at(60)), Some(at(60)));
        assert_eq!(snapshot_ends(&open_since(10), None, at(10)), None);
    }

    #[test]
    fn a_plate_applies_only_near_the_holders_start() {
        let window = Duration::seconds(600);
        assert!(plate_applies(at(0), at(600), window));
        assert!(!plate_applies(at(0), at(601), window));
        assert!(plate_applies(at(600), at(0), window));
        assert!(!plate_applies(at(601), at(0), window));
    }
}
