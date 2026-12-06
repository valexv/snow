//! Paces eframe's redraws to the display's refresh on Windows, without vsync.
//!
//! With vsync, the OpenGL buffer swap blocks the main thread for nearly the whole of each
//! refresh, as the driver queues frames ahead, and what is drawn reaches the screen a
//! refresh or more later. Instead, as on macOS, vsync is off and at most one redraw goes
//! through per refresh of the compositor (DWM), right after it. A redraw asked for sooner
//! is held back, and the event loop waits until the next refresh to do it.
//!
//! DWM composes windowed OpenGL, so this doesn't tear in a window. SNOW_WIN_VSYNC=1 goes
//! back to vsync.

use std::time::{Duration, Instant};

/// How long after the refresh the event loop wakes for a held redraw, against a timer
/// that fires a little early
const WAKE_MARGIN: Duration = Duration::from_micros(300);

pub struct FramePacer {
    /// The refresh the last redraw let through followed
    last_redraw: Option<Instant>,
    /// When the next refresh is due, once a redraw is held back for it
    next_refresh: Option<Instant>,
}

impl FramePacer {
    /// A frame pacer, if the compositor tells its refreshes
    pub fn new() -> Option<Self> {
        if std::env::var_os("SNOW_WIN_VSYNC").is_some() {
            return None;
        }
        crate::dwm_timing::refresh_grid()?;
        Some(Self {
            last_redraw: None,
            next_refresh: None,
        })
    }

    /// Whether a redraw can go ahead now: once per refresh of the display. If not, it is
    /// held back until the next refresh, which [`Self::next_wake`] tells.
    pub fn try_redraw(&mut self, _window_id: winit::window::WindowId) -> bool {
        let now = Instant::now();
        let Some((refresh, period)) = crate::dwm_timing::refresh_grid() else {
            return true;
        };
        let Some(last) = crate::frame_choice::last_at_or_before(refresh, period, now) else {
            return true;
        };
        // The same refresh as the last redraw, give or take the compositor's rounding
        if self.last_redraw.is_some_and(|l| last < l + period / 2) {
            self.next_refresh = Some(last + period);
            return false;
        }
        self.last_redraw = Some(last);
        self.next_refresh = None;
        true
    }

    /// When to wake the event loop for a held redraw
    pub fn next_wake(&self) -> Option<Instant> {
        self.next_refresh.map(|t| t + WAKE_MARGIN)
    }
}

/// The compositor's refreshes are taken in frame_choice
pub const fn last_refresh() -> Option<(Instant, Duration)> {
    None
}
