import { Link } from "react-router-dom";

export default function ShortCard({ video }) {
  return (
    <article className="short-card">
      <Link
        className="short-thumbnail"
        to={`/shorts/${video.id}`}
        aria-label={`Watch Short: ${video.title}`}
      >
        <img src={video.thumbnail} alt="" loading="lazy" />
      </Link>

      <h3 className="short-title">
        <Link to={`/shorts/${video.id}`}>{video.title}</Link>
      </h3>
      <p className="short-meta">{video.views} views</p>
    </article>
  );
}
