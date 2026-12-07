import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { ThumbsUp, X } from "lucide-react";
import axiosClient from "../../api/axiosClient";
import { avatarFor, formatUploadedDate, formatViews } from "../../utils/format";

function isSignedIn() {
  return Boolean(localStorage.getItem("accessToken") || localStorage.getItem("refreshToken"));
}

function CommentBody({ comment, onLike }) {
  return (
    <div className="shorts-comment-body">
      <p className="shorts-comment-meta">
        <Link to={`/channel/${comment.user}`}>@{comment.username}</Link>
        <span>{formatUploadedDate(comment.created_at)}</span>
      </p>
      <p className="shorts-comment-text">{comment.content}</p>
      <button
        type="button"
        className={`shorts-comment-like${comment.user_reaction === "like" ? " active" : ""}`}
        onClick={() => onLike(comment)}
        aria-pressed={comment.user_reaction === "like"}
        aria-label="Like comment"
      >
        <ThumbsUp size={14} fill={comment.user_reaction === "like" ? "currentColor" : "none"} />
        {comment.likes_count > 0 && formatViews(comment.likes_count)}
      </button>
    </div>
  );
}

export default function ShortsComments({ video, onClose, onCountChange, onNotice }) {
  const [comments, setComments] = useState([]);
  const [count, setCount] = useState(0);
  const [nextPage, setNextPage] = useState(null);
  const [loading, setLoading] = useState(true);
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState("");
  const [text, setText] = useState("");
  const [replyTo, setReplyTo] = useState(null);
  const [posting, setPosting] = useState(false);
  const [openReplies, setOpenReplies] = useState({});

  const fetchPage = useCallback(
    async (page) => {
      const { data } = await axiosClient.get(`videos/${video.id}/comments/`, { params: { page } });
      if (Array.isArray(data)) return { results: data, count: data.length, next: null };
      return data;
    },
    [video.id]
  );

  useEffect(() => {
    let cancelled = false;
    fetchPage(1)
      .then((data) => {
        if (cancelled) return;
        setComments(data.results || []);
        setCount(data.count ?? 0);
        setNextPage(data.next ? 2 : null);
      })
      .catch(() => !cancelled && setError("Couldn't load comments."))
      .finally(() => !cancelled && setLoading(false));
    return () => {
      cancelled = true;
    };
  }, [fetchPage]);

  useEffect(() => {
    function handleKeyDown(event) {
      if (event.key === "Escape") onClose();
    }
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [onClose]);

  async function loadMore() {
    if (!nextPage || loadingMore) return;
    setLoadingMore(true);
    try {
      const data = await fetchPage(nextPage);
      setComments((previous) => {
        const seen = new Set(previous.map((comment) => comment.id));
        return [...previous, ...(data.results || []).filter((comment) => !seen.has(comment.id))];
      });
      setNextPage(data.next ? nextPage + 1 : null);
    } catch {
      onNotice("Couldn't load more comments.");
    } finally {
      setLoadingMore(false);
    }
  }

  async function submit(event) {
    event.preventDefault();
    const content = text.trim();
    if (!content || posting) return;
    if (!isSignedIn()) {
      onNotice("Sign in to comment.");
      return;
    }

    setPosting(true);
    try {
      const { data } = await axiosClient.post(`videos/${video.id}/comments/`, {
        content,
        parent: replyTo?.id ?? null,
      });
      if (replyTo) {
        setComments((previous) =>
          previous.map((comment) =>
            comment.id === replyTo.id
              ? { ...comment, replies: [...(comment.replies || []), data] }
              : comment
          )
        );
        setOpenReplies((previous) => ({ ...previous, [replyTo.id]: true }));
      } else {
        setComments((previous) => [data, ...previous]);
        setCount(count + 1);
        onCountChange(count + 1);
      }
      setText("");
      setReplyTo(null);
    } catch (postError) {
      onNotice(
        postError.response?.status === 401
          ? "Your session expired. Sign in again."
          : "Couldn't post your comment."
      );
    } finally {
      setPosting(false);
    }
  }

  async function likeComment(comment) {
    if (!isSignedIn()) {
      onNotice("Sign in to like comments.");
      return;
    }
    try {
      const { data } = await axiosClient.post(`videos/comments/${comment.id}/reaction/`, {
        reaction: "like",
      });
      const changes = {
        likes_count: data.likes_count,
        dislikes_count: data.dislikes_count,
        user_reaction: data.user_reaction,
      };
      setComments((previous) =>
        previous.map((item) => {
          if (item.id === comment.id) return { ...item, ...changes };
          if (!item.replies?.some((reply) => reply.id === comment.id)) return item;
          return {
            ...item,
            replies: item.replies.map((reply) =>
              reply.id === comment.id ? { ...reply, ...changes } : reply
            ),
          };
        })
      );
    } catch {
      onNotice("Couldn't save your reaction.");
    }
  }

  return (
    <aside className="shorts-comments" aria-label="Comments">
      <header className="shorts-comments-header">
        <h2>
          Comments <span>{formatViews(count)}</span>
        </h2>
        <button type="button" onClick={onClose} aria-label="Close comments">
          <X size={22} />
        </button>
      </header>

      <div className="shorts-comments-list">
        {loading && (
          <div className="shorts-comments-state" role="status">
            <span className="shorts-spinner" aria-hidden="true" />
          </div>
        )}
        {!loading && error && (
          <p className="shorts-comments-state" role="alert">
            {error}
          </p>
        )}
        {!loading && !error && comments.length === 0 && (
          <p className="shorts-comments-state">No comments yet. Start the conversation.</p>
        )}

        {comments.map((comment) => (
          <article key={comment.id} className="shorts-comment">
            <img src={avatarFor(comment.username)} alt="" />
            <div>
              <CommentBody comment={comment} onLike={likeComment} />
              <button
                type="button"
                className="shorts-comment-reply"
                onClick={() => setReplyTo(comment)}
              >
                Reply
              </button>
              {comment.replies?.length > 0 && (
                <button
                  type="button"
                  className="shorts-comment-toggle"
                  onClick={() =>
                    setOpenReplies((previous) => ({ ...previous, [comment.id]: !previous[comment.id] }))
                  }
                  aria-expanded={Boolean(openReplies[comment.id])}
                >
                  {openReplies[comment.id] ? "Hide" : "View"} {comment.replies.length}{" "}
                  {comment.replies.length === 1 ? "reply" : "replies"}
                </button>
              )}
              {openReplies[comment.id] &&
                comment.replies.map((reply) => (
                  <div key={reply.id} className="shorts-comment shorts-reply">
                    <img src={avatarFor(reply.username)} alt="" />
                    <CommentBody comment={reply} onLike={likeComment} />
                  </div>
                ))}
            </div>
          </article>
        ))}

        {nextPage && !loading && (
          <button type="button" className="shorts-comments-more" onClick={loadMore} disabled={loadingMore}>
            {loadingMore ? "Loading…" : "Show more comments"}
          </button>
        )}
      </div>

      <form className="shorts-comment-form" onSubmit={submit}>
        {replyTo && (
          <p className="shorts-replying">
            Replying to @{replyTo.username}
            <button type="button" onClick={() => setReplyTo(null)} aria-label="Cancel reply">
              <X size={14} />
            </button>
          </p>
        )}
        <div>
          <input
            value={text}
            onChange={(event) => setText(event.target.value)}
            placeholder={isSignedIn() ? "Add a comment…" : "Sign in to comment"}
            aria-label="Add a comment"
            maxLength={1000}
          />
          <button type="submit" disabled={!text.trim() || posting}>
            {posting ? "Posting…" : "Comment"}
          </button>
        </div>
      </form>
    </aside>
  );
}
