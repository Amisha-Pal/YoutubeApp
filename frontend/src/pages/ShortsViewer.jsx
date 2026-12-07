import { useCallback, useEffect, useRef, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { ChevronDown, ChevronUp, Clapperboard } from "lucide-react";
import PageLayout from "../components/PageLayout";
import ShortPlayer from "../components/shorts/ShortPlayer";
import ShortsComments from "../components/shorts/ShortsComments";
import axiosClient from "../api/axiosClient";

const WHEEL_COOLDOWN_MS = 600;
const SWIPE_THRESHOLD_PX = 50;

// Adds videos that are not in the feed yet, keeping order; never adds a non-Short.
function mergeShorts(current, incoming) {
  const seen = new Set(current.map((video) => video.id));
  const added = incoming.filter((video) => video.is_short && !seen.has(video.id));
  return added.length ? [...current, ...added] : current;
}

export default function ShortsViewer() {
  const { id } = useParams();
  const navigate = useNavigate();

  const [shorts, setShorts] = useState([]);
  const [activeIndex, setActiveIndex] = useState(0);
  const [loading, setLoading] = useState(true);
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState("");
  const [reloadKey, setReloadKey] = useState(0);
  const [commentsOpen, setCommentsOpen] = useState(false);
  const [muted, setMuted] = useState(() => localStorage.getItem("shortsMuted") === "true");
  const [volume, setVolume] = useState(() => {
    const saved = Number(localStorage.getItem("shortsVolume"));
    return Number.isFinite(saved) && saved > 0 && saved <= 1 ? saved : 1;
  });
  const [notice, setNotice] = useState("");

  const viewerRef = useRef(null);
  const feedRef = useRef(null);
  const slideRefs = useRef([]);
  const shortsRef = useRef([]);
  const activeIndexRef = useRef(0);
  const nextPageRef = useRef(null);
  const loadingMoreRef = useRef(false);
  const lastWheelRef = useRef(0);
  const noticeTimer = useRef(null);

  useEffect(() => {
    shortsRef.current = shorts;
  }, [shorts]);

  const showNotice = useCallback((message) => {
    setNotice(message);
    window.clearTimeout(noticeTimer.current);
    noticeTimer.current = window.setTimeout(() => setNotice(""), 3000);
  }, []);

  useEffect(() => () => window.clearTimeout(noticeTimer.current), []);

  const loadMore = useCallback(async () => {
    const page = nextPageRef.current;
    if (!page || loadingMoreRef.current) return;

    loadingMoreRef.current = true;
    setLoadingMore(true);
    try {
      const { data } = await axiosClient.get("videos/", {
        params: { type: "shorts", sort: "latest", page },
      });
      nextPageRef.current = data.next ? page + 1 : null;
      setShorts((previous) => mergeShorts(previous, data.results || []));
    } catch {
      showNotice("Couldn't load more Shorts.");
    } finally {
      loadingMoreRef.current = false;
      setLoadingMore(false);
    }
  }, [showNotice]);

  // Load the selected Short plus the Shorts feed; later URL changes made by
  // scrolling only move to a Short that is already in the feed.
  useEffect(() => {
    const index = shortsRef.current.findIndex((video) => String(video.id) === String(id));
    if (index !== -1) {
      if (index !== activeIndexRef.current) {
        slideRefs.current[index]?.scrollIntoView({ block: "start" });
      }
      return undefined;
    }

    let cancelled = false;

    async function loadFeed() {
      setLoading(true);
      setError("");
      try {
        const [selected, feed] = await Promise.all([
          axiosClient.get(`videos/${id}/`),
          axiosClient.get("videos/", { params: { type: "shorts", sort: "latest" } }),
        ]);
        if (cancelled) return;

        if (!selected.data.is_short) {
          // Regular videos always play on the normal Watch page.
          navigate(`/watch/${id}`, { replace: true });
          return;
        }

        nextPageRef.current = feed.data.next ? 2 : null;
        activeIndexRef.current = 0;
        setActiveIndex(0);
        setShorts(mergeShorts([selected.data], feed.data.results || []));
      } catch (loadError) {
        if (cancelled) return;
        setError(
          loadError.response?.status === 404
            ? "This Short isn't available."
            : "Couldn't load Shorts. Check your connection and try again."
        );
      } finally {
        if (!cancelled) setLoading(false);
      }
    }

    loadFeed();
    return () => {
      cancelled = true;
    };
  }, [id, reloadKey, navigate]);

  const activate = useCallback(
    (index) => {
      const video = shortsRef.current[index];
      if (!video || index === activeIndexRef.current) return;

      activeIndexRef.current = index;
      setActiveIndex(index);
      navigate(`/shorts/${video.id}`, { replace: true });

      if (index >= shortsRef.current.length - 3) loadMore();
    },
    [navigate, loadMore]
  );

  // The Short that fills most of the feed is the one that plays.
  useEffect(() => {
    const feed = feedRef.current;
    if (!feed || shorts.length === 0) return undefined;

    const observer = new IntersectionObserver(
      (entries) => {
        entries.forEach((entry) => {
          if (entry.isIntersecting && entry.intersectionRatio >= 0.6) {
            activate(Number(entry.target.dataset.index));
          }
        });
      },
      { root: feed, threshold: [0.6] }
    );
    slideRefs.current.slice(0, shorts.length).forEach((slide) => slide && observer.observe(slide));
    return () => observer.disconnect();
  }, [shorts.length, activate]);

  const goTo = useCallback((index) => {
    const target = Math.max(0, Math.min(index, shortsRef.current.length - 1));
    slideRefs.current[target]?.scrollIntoView({ behavior: "smooth", block: "start" });
  }, []);

  // Keyboard and mouse wheel move exactly one Short at a time.
  useEffect(() => {
    function handleKeyDown(event) {
      const tag = event.target.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA" || event.target.isContentEditable) return;
      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        event.preventDefault();
        goTo(activeIndexRef.current + (event.key === "ArrowDown" ? 1 : -1));
      }
    }

    const viewer = viewerRef.current;
    function handleWheel(event) {
      if (event.target.closest?.(".shorts-comments") || Math.abs(event.deltaY) < 10) return;
      event.preventDefault();
      const now = Date.now();
      if (now - lastWheelRef.current < WHEEL_COOLDOWN_MS) return;
      lastWheelRef.current = now;
      goTo(activeIndexRef.current + (event.deltaY > 0 ? 1 : -1));
    }

    // Touch swipes are handled here (the feed sets touch-action: none) so one
    // swipe always moves exactly one Short.
    let touchStart = null;
    function handleTouchStart(event) {
      if (event.target.closest?.(".shorts-comments") || event.touches.length !== 1) return;
      touchStart = { x: event.touches[0].clientX, y: event.touches[0].clientY };
    }
    function handleTouchEnd(event) {
      if (!touchStart) return;
      const touch = event.changedTouches[0];
      const deltaY = touchStart.y - touch.clientY;
      const deltaX = touchStart.x - touch.clientX;
      touchStart = null;
      if (Math.abs(deltaY) < SWIPE_THRESHOLD_PX || Math.abs(deltaY) < Math.abs(deltaX)) return;
      goTo(activeIndexRef.current + (deltaY > 0 ? 1 : -1));
    }

    window.addEventListener("keydown", handleKeyDown);
    viewer?.addEventListener("wheel", handleWheel, { passive: false });
    viewer?.addEventListener("touchstart", handleTouchStart, { passive: true });
    viewer?.addEventListener("touchend", handleTouchEnd);
    return () => {
      window.removeEventListener("keydown", handleKeyDown);
      viewer?.removeEventListener("wheel", handleWheel);
      viewer?.removeEventListener("touchstart", handleTouchStart);
      viewer?.removeEventListener("touchend", handleTouchEnd);
    };
  }, [goTo, loading, error]);

  function toggleMute() {
    setMuted((previous) => {
      localStorage.setItem("shortsMuted", String(!previous));
      return !previous;
    });
  }

  function changeVolume(value) {
    setVolume(value);
    localStorage.setItem("shortsVolume", String(value));
    if (value > 0 && muted) toggleMute();
  }

  const updateShort = useCallback((videoId, changes) => {
    setShorts((previous) =>
      previous.map((video) => (video.id === videoId ? { ...video, ...changes } : video))
    );
  }, []);

  const activeShort = shorts[activeIndex];

  let content;
  if (loading) {
    content = (
      <div className="shorts-viewer-state" role="status">
        <span className="shorts-spinner" aria-hidden="true" />
        <p>Loading Shorts…</p>
      </div>
    );
  } else if (error) {
    content = (
      <div className="shorts-viewer-state" role="alert">
        <Clapperboard size={48} aria-hidden="true" />
        <p>{error}</p>
        <div className="shorts-state-actions">
          <button type="button" onClick={() => setReloadKey((key) => key + 1)}>
            Try again
          </button>
          <Link to="/shorts">Browse Shorts</Link>
        </div>
      </div>
    );
  } else if (shorts.length === 0) {
    content = (
      <div className="shorts-viewer-state">
        <Clapperboard size={48} aria-hidden="true" />
        <p>No Shorts yet.</p>
        <Link to="/">Back to Home</Link>
      </div>
    );
  } else {
    content = (
      <>
        <div className="shorts-feed" ref={feedRef}>
          {shorts.map((video, index) => (
            <section
              key={video.id}
              className="shorts-slide"
              data-index={index}
              ref={(node) => {
                slideRefs.current[index] = node;
              }}
              aria-label={`Short ${index + 1} of ${shorts.length}: ${video.title}`}
            >
              <ShortPlayer
                video={video}
                active={index === activeIndex}
                nearby={Math.abs(index - activeIndex) <= 1}
                muted={muted}
                volume={volume}
                onToggleMute={toggleMute}
                onVolumeChange={changeVolume}
                commentsOpen={commentsOpen && index === activeIndex}
                onToggleComments={() => setCommentsOpen((open) => !open)}
                onUpdate={updateShort}
                onNotice={showNotice}
              />
            </section>
          ))}
          {loadingMore && (
            <div className="shorts-loading-more" role="status">
              <span className="shorts-spinner" aria-hidden="true" />
              Loading more Shorts…
            </div>
          )}
        </div>

        <div className="shorts-nav-buttons">
          <button
            type="button"
            aria-label="Previous Short"
            disabled={activeIndex === 0}
            onClick={() => goTo(activeIndex - 1)}
          >
            <ChevronUp size={24} />
          </button>
          <button
            type="button"
            aria-label="Next Short"
            disabled={activeIndex >= shorts.length - 1}
            onClick={() => goTo(activeIndex + 1)}
          >
            <ChevronDown size={24} />
          </button>
        </div>

        {commentsOpen && activeShort && (
          <ShortsComments
            key={activeShort.id}
            video={activeShort}
            onClose={() => setCommentsOpen(false)}
            onCountChange={(count) => updateShort(activeShort.id, { comments_count: count })}
            onNotice={showNotice}
          />
        )}
      </>
    );
  }

  return (
    <PageLayout>
      <div
        ref={viewerRef}
        className={`shorts-viewer${commentsOpen ? " comments-open" : ""}`}
      >
        {content}
        {notice && (
          <p className="shorts-notice" role="status">
            {notice}
          </p>
        )}
      </div>
    </PageLayout>
  );
}
