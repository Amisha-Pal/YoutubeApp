import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import {
  Maximize,
  MessageSquareText,
  Minimize,
  Pause,
  Play,
  Share2,
  ThumbsDown,
  ThumbsUp,
  Volume2,
  VolumeX,
} from "lucide-react";
import axiosClient from "../../api/axiosClient";
import { toAbsoluteMediaUrl } from "../../api/config";
import { useHistory } from "../../context/HistoryContext";
import { getCurrentUserId } from "../../utils/auth";
import { avatarFor, formatVideo, formatViews } from "../../utils/format";

const SUBSCRIPTION_EVENT = "shorts:subscription-changed";
const HASHTAG_PATTERN = /#[\p{L}\p{N}_]+/gu;

function playbackSource(video) {
  // Same default as the Watch page's "Auto" quality: the original upload.
  const qualities = video.video_qualities || {};
  const url = video.video_file || qualities["720p"] || qualities["480p"] || qualities["360p"];
  return url ? toAbsoluteMediaUrl(url) : "";
}

function isSignedIn() {
  return Boolean(localStorage.getItem("accessToken") || localStorage.getItem("refreshToken"));
}

export default function ShortPlayer({
  video,
  active,
  nearby,
  muted,
  volume,
  onToggleMute,
  onVolumeChange,
  commentsOpen,
  onToggleComments,
  onUpdate,
  onNotice,
}) {
  const playerRef = useRef(null);
  const videoRef = useRef(null);
  const loadedExtrasRef = useRef(false);
  const viewCountedRef = useRef(false);
  const sourceRefreshedRef = useRef(false);
  const { addToHistory } = useHistory();

  const [source, setSource] = useState(() => playbackSource(video));
  const [paused, setPaused] = useState(false);
  const [buffering, setBuffering] = useState(true);
  const [playError, setPlayError] = useState("");
  const [progress, setProgress] = useState(0);
  const [fullscreen, setFullscreen] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const [reactionBusy, setReactionBusy] = useState(false);
  const [channel, setChannel] = useState(null);
  const [subscribing, setSubscribing] = useState(false);

  const isOwnChannel = String(getCurrentUserId()) === String(video.owner);
  const hashtags = [...new Set(`${video.title} ${video.description || ""}`.match(HASHTAG_PATTERN) || [])];
  const description = (video.description || "")
    .replace(HASHTAG_PATTERN, "")
    .replace(/[ \t]+$/gm, "")
    .trim();
  const avatar = channel?.channel_customization?.profile_picture || avatarFor(video.owner_username);

  // Only the active Short plays; every other one is paused and rewound.
  useEffect(() => {
    const element = videoRef.current;
    if (!element) return;

    if (!active) {
      element.pause();
      element.currentTime = 0;
      return;
    }

    element.muted = muted;
    element.play().catch((error) => {
      if (error.name !== "NotAllowedError") return;
      // Browsers block autoplay with sound until the user interacts; retry muted.
      element.muted = true;
      if (!muted) onToggleMute();
      element.play().catch(() => setPaused(true));
    });
    // Re-run only when this Short becomes active or its source changes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [active, source]);

  useEffect(() => {
    const element = videoRef.current;
    if (!element) return;
    element.muted = muted;
    element.volume = volume;
  }, [muted, volume, nearby]);

  // Channel, comment count, view count and history load once, when first shown.
  useEffect(() => {
    if (!active || loadedExtrasRef.current) return;
    loadedExtrasRef.current = true;

    axiosClient
      .get(`videos/channels/${video.owner}/`)
      .then(({ data }) => setChannel(data))
      .catch(() => setChannel(null));

    if (video.comments_count == null) {
      axiosClient
        .get(`videos/${video.id}/comments/`)
        .then(({ data }) =>
          onUpdate(video.id, { comments_count: Array.isArray(data) ? data.length : data.count ?? 0 })
        )
        .catch(() => {});
    }

    addToHistory(formatVideo(video));
  }, [active, video, onUpdate, addToHistory]);

  useEffect(() => {
    function handleSubscription(event) {
      if (String(event.detail.owner) !== String(video.owner)) return;
      setChannel((previous) => (previous ? { ...previous, ...event.detail.data } : previous));
    }
    window.addEventListener(SUBSCRIPTION_EVENT, handleSubscription);
    return () => window.removeEventListener(SUBSCRIPTION_EVENT, handleSubscription);
  }, [video.owner]);

  useEffect(() => {
    function handleFullscreenChange() {
      setFullscreen(document.fullscreenElement === playerRef.current);
    }
    document.addEventListener("fullscreenchange", handleFullscreenChange);
    return () => document.removeEventListener("fullscreenchange", handleFullscreenChange);
  }, []);

  function countView() {
    if (viewCountedRef.current) return;
    viewCountedRef.current = true;
    axiosClient
      .post(`videos/${video.id}/view/`)
      .then(({ data }) => onUpdate(video.id, { views_count: data.views_count }))
      .catch(() => {
        viewCountedRef.current = false;
      });
  }

  function togglePlay() {
    const element = videoRef.current;
    if (!element) return;
    if (element.paused) {
      element.play().catch(() => setPaused(true));
    } else {
      element.pause();
    }
  }

  async function handleVideoError() {
    // Signed media URLs expire; fetch fresh ones once before giving up.
    if (!sourceRefreshedRef.current) {
      sourceRefreshedRef.current = true;
      try {
        const { data } = await axiosClient.get(`videos/${video.id}/`);
        const fresh = playbackSource(data);
        if (fresh && fresh !== source) {
          setSource(fresh);
          return;
        }
      } catch {
        // Fall through to the error message.
      }
    }
    setBuffering(false);
    setPlayError("This Short can't be played right now.");
  }

  function seek(event) {
    const element = videoRef.current;
    if (!element?.duration) return;
    const bounds = event.currentTarget.getBoundingClientRect();
    element.currentTime = ((event.clientX - bounds.left) / bounds.width) * element.duration;
  }

  function toggleFullscreen() {
    if (document.fullscreenElement) {
      document.exitFullscreen?.();
    } else {
      playerRef.current?.requestFullscreen?.().catch(() => onNotice("Fullscreen isn't available."));
    }
  }

  async function react(reaction) {
    if (!isSignedIn()) {
      onNotice(`Sign in to ${reaction} this Short.`);
      return;
    }
    if (reactionBusy) return;

    setReactionBusy(true);
    try {
      const { data } = await axiosClient.post(`videos/${video.id}/reaction/`, { reaction });
      onUpdate(video.id, {
        likes_count: data.likes_count,
        dislikes_count: data.dislikes_count,
        user_reaction: data.user_reaction,
      });
    } catch (error) {
      onNotice(
        error.response?.status === 401
          ? "Your session expired. Sign in again."
          : error.response?.data?.error || "Couldn't save your reaction."
      );
    } finally {
      setReactionBusy(false);
    }
  }

  async function toggleSubscription() {
    if (!isSignedIn()) {
      onNotice("Sign in to subscribe.");
      return;
    }
    if (subscribing) return;

    setSubscribing(true);
    try {
      const endpoint = `videos/channels/${video.owner}/subscribe/`;
      const { data } = channel?.is_subscribed
        ? await axiosClient.delete(endpoint)
        : await axiosClient.post(endpoint);
      const changes = {
        is_subscribed: data.is_subscribed,
        subscribers_count: data.subscribers_count,
      };
      window.dispatchEvent(
        new CustomEvent(SUBSCRIPTION_EVENT, { detail: { owner: video.owner, data: changes } })
      );
    } catch (error) {
      onNotice(error.response?.data?.detail || error.response?.data?.error || "Couldn't update your subscription.");
    } finally {
      setSubscribing(false);
    }
  }

  async function share() {
    const url = `${window.location.origin}/shorts/${video.id}`;
    try {
      if (navigator.share) {
        await navigator.share({ title: video.title, url });
        return;
      }
      await navigator.clipboard.writeText(url);
      onNotice("Link copied to clipboard.");
    } catch (error) {
      if (error.name !== "AbortError") onNotice("Couldn't copy the link.");
    }
  }

  const liked = video.user_reaction === "like";
  const disliked = video.user_reaction === "dislike";

  return (
    <div className="short-stage">
      <div className={`short-player${paused ? " is-paused" : ""}`} ref={playerRef}>
        {nearby ? (
          <video
            ref={videoRef}
            className="short-video"
            src={source || undefined}
            poster={video.thumbnail ? toAbsoluteMediaUrl(video.thumbnail) : undefined}
            loop
            playsInline
            preload={active ? "auto" : "metadata"}
            onClick={togglePlay}
            onPlay={() => {
              setPaused(false);
              setPlayError("");
              countView();
            }}
            onPause={() => setPaused(true)}
            onWaiting={() => setBuffering(true)}
            onPlaying={() => setBuffering(false)}
            onCanPlay={() => setBuffering(false)}
            onTimeUpdate={(event) => {
              const { currentTime, duration } = event.currentTarget;
              setProgress(duration ? (currentTime / duration) * 100 : 0);
            }}
            onError={handleVideoError}
          />
        ) : (
          video.thumbnail && (
            <img className="short-video" src={toAbsoluteMediaUrl(video.thumbnail)} alt="" loading="lazy" />
          )
        )}

        <div className="short-top-controls">
          <button type="button" onClick={togglePlay} aria-label={paused ? "Play" : "Pause"}>
            {paused ? <Play size={20} /> : <Pause size={20} />}
          </button>
          <div className="short-volume">
            <button type="button" onClick={onToggleMute} aria-label={muted ? "Unmute" : "Mute"}>
              {muted || volume === 0 ? <VolumeX size={20} /> : <Volume2 size={20} />}
            </button>
            <input
              type="range"
              min="0"
              max="1"
              step="0.05"
              value={muted ? 0 : volume}
              onChange={(event) => onVolumeChange(Number(event.target.value))}
              aria-label="Volume"
            />
          </div>
          <button
            type="button"
            className="short-fullscreen"
            onClick={toggleFullscreen}
            aria-label={fullscreen ? "Exit fullscreen" : "Fullscreen"}
          >
            {fullscreen ? <Minimize size={20} /> : <Maximize size={20} />}
          </button>
        </div>

        {active && buffering && !playError && (
          <span className="shorts-spinner short-buffering" role="status" aria-label="Loading video" />
        )}
        {paused && !playError && !buffering && (
          <button type="button" className="short-center-play" onClick={togglePlay} aria-label="Play">
            <Play size={36} />
          </button>
        )}
        {playError && (
          <p className="short-error" role="alert">
            {playError}
          </p>
        )}

        <div className="short-info">
          <div className="short-channel">
            <Link to={`/channel/${video.owner}`} className="short-channel-link">
              <img src={avatar} alt="" />
              <span>@{video.owner_username}</span>
            </Link>
            {!isOwnChannel && (
              <button
                type="button"
                className={`short-subscribe${channel?.is_subscribed ? " subscribed" : ""}`}
                onClick={toggleSubscription}
                disabled={subscribing}
              >
                {channel?.is_subscribed ? "Subscribed" : "Subscribe"}
              </button>
            )}
          </div>
          <h2 className="short-info-title">{video.title}</h2>
          {description && (
            <button
              type="button"
              className={`short-description${expanded ? " expanded" : ""}`}
              onClick={() => setExpanded((value) => !value)}
              aria-expanded={expanded}
            >
              {description}
            </button>
          )}
          {hashtags.length > 0 && (
            <p className="short-hashtags">
              {hashtags.map((tag) => (
                <Link key={tag} to={`/search?q=${encodeURIComponent(tag)}`}>
                  {tag}
                </Link>
              ))}
            </p>
          )}
          <p className="short-views">{formatViews(video.views_count)} views</p>
        </div>

        <div
          className="short-progress"
          onClick={seek}
          role="progressbar"
          aria-label="Video progress"
          aria-valuemin={0}
          aria-valuemax={100}
          aria-valuenow={Math.round(progress)}
        >
          <span style={{ width: `${progress}%` }} />
        </div>
      </div>

      <div className="short-actions">
        <div className="short-action">
          <button
            type="button"
            className={liked ? "active" : ""}
            onClick={() => react("like")}
            disabled={reactionBusy}
            aria-pressed={liked}
            aria-label="Like this Short"
          >
            <ThumbsUp size={24} fill={liked ? "currentColor" : "none"} />
          </button>
          <span>{formatViews(video.likes_count)}</span>
        </div>
        <div className="short-action">
          <button
            type="button"
            className={disliked ? "active" : ""}
            onClick={() => react("dislike")}
            disabled={reactionBusy}
            aria-pressed={disliked}
            aria-label="Dislike this Short"
          >
            <ThumbsDown size={24} fill={disliked ? "currentColor" : "none"} />
          </button>
          <span>Dislike</span>
        </div>
        <div className="short-action">
          <button
            type="button"
            className={commentsOpen ? "active" : ""}
            onClick={onToggleComments}
            aria-expanded={commentsOpen}
            aria-label="Comments"
          >
            <MessageSquareText size={24} />
          </button>
          <span>{video.comments_count == null ? "Comments" : formatViews(video.comments_count)}</span>
        </div>
        <div className="short-action">
          <button type="button" onClick={share} aria-label="Share this Short">
            <Share2 size={24} />
          </button>
          <span>Share</span>
        </div>
        <Link to={`/channel/${video.owner}`} className="short-action-avatar" aria-label={`${video.owner_username}'s channel`}>
          <img src={avatar} alt="" />
        </Link>
      </div>
    </div>
  );
}
