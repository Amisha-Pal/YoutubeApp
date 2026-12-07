import { useRef } from "react";
import { ChevronLeft, ChevronRight, Clapperboard } from "lucide-react";
import ShortCard from "./ShortCard";

export default function ShortsShelf({ shorts }) {
  const rowRef = useRef(null);

  if (shorts.length === 0) return null;

  function scrollRow(direction) {
    const row = rowRef.current;
    row?.scrollBy({ left: direction * row.clientWidth * 0.8, behavior: "smooth" });
  }

  return (
    <section className="shorts-shelf" aria-labelledby="shorts-shelf-title">
      <header className="shorts-shelf-header">
        <Clapperboard size={24} className="shorts-icon" aria-hidden="true" />
        <h2 id="shorts-shelf-title">Shorts</h2>
        <div className="shorts-shelf-nav">
          <button type="button" aria-label="Scroll Shorts left" onClick={() => scrollRow(-1)}>
            <ChevronLeft size={20} />
          </button>
          <button type="button" aria-label="Scroll Shorts right" onClick={() => scrollRow(1)}>
            <ChevronRight size={20} />
          </button>
        </div>
      </header>

      <div className="shorts-row" ref={rowRef}>
        {shorts.map((video) => (
          <ShortCard key={video.id} video={video} />
        ))}
      </div>
    </section>
  );
}
