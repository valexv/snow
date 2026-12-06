//! How eframe's redraws reach the screen on Windows, set by SNOW_WIN_PRESENT:
//! - `vsync` (the default): the buffer swap waits for the refresh. Smooth, but the
//!   driver queues frames ahead, which can delay what's drawn by a refresh or more.
//! - `finish`: vsync, and the main thread waits for the GPU after each swap
//!   (glFinish), so no frames queue ahead.
//! - `dwmflush`: no vsync; after each swap the main thread waits for the compositor
//!   (DwmFlush), which presents in step with it, again without a queue.
//! - `dwm`: no vsync; the frame pacer below lets one redraw through per refresh of the
//!   compositor. The main thread stays free, but frames judder: the compositor shows
//!   whatever is finished when it composes, and the GPU doesn't always finish in time.
//!
//! The rest of this is the `dwm` frame pacer.
//!
//! With vsync, the OpenGL buffer swap blocks the main thread for nearly the whole of each
//! refresh, as the driver queues frames ahead, and what is drawn reaches the screen a
//! refresh or more later. Instead, as on macOS, vsync is off and at most one redraw goes
//! through per refresh of the compositor (DWM), right after it. A redraw asked for sooner
//! is held back, and the event loop waits until the next refresh to do it.
//!
//! DWM composes windowed OpenGL, so this doesn't tear in a window. SNOW_WIN_VSYNC=1 goes
//! back to vsync.

use std::sync::OnceLock;
use std::time::{Duration, Instant};

use windows_sys::Win32::Graphics::Dwm::DwmFlush;
use windows_sys::Win32::Graphics::OpenGL::glFinish;

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
enum Present {
    Vsync,
    Finish,
    DwmFlush,
    Dwm,
}

fn present() -> Present {
    static PRESENT: OnceLock<Present> = OnceLock::new();
    *PRESENT.get_or_init(|| {
        let present = match std::env::var("SNOW_WIN_PRESENT").as_deref() {
            Ok("finish") => Present::Finish,
            Ok("dwmflush") => Present::DwmFlush,
            Ok("dwm") => Present::Dwm,
            _ => Present::Vsync,
        };
        log::info!("Presenting frames by {present:?}");
        present
    })
}

/// Whether the buffer swap waits for the refresh
pub fn vsync(_paced: bool) -> bool {
    matches!(present(), Present::Vsync | Present::Finish)
}

/// After eframe's redraw and buffer swap
pub fn after_redraw() {
    match present() {
        // SAFETY: on the main thread, whose OpenGL context eframe made current to draw
        Present::Finish => unsafe { glFinish() },
        // SAFETY: no arguments; it fails without a compositor, which is ignored
        Present::DwmFlush => {
            unsafe { DwmFlush() };
        }
        Present::Vsync | Present::Dwm => (),
    }
    // Judder log: when the redraw ended, after the refresh it followed
    if let Some((refresh, period)) = crate::dwm_timing::refresh_grid() {
        let now = Instant::now();
        if let Some(last) = crate::frame_choice::last_at_or_before(refresh, period, now) {
            snow_core::judder_log::log("pend", (now - last).as_micros() as i64, 0, 0);
        }
    }
}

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
        if present() != Present::Dwm {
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
