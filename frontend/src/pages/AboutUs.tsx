import { buildWhatsAppLink } from '../utils/whatsapp'
import PhotoFrame from '../components/ui/PhotoFrame'
import './AboutUs.css'

export default function AboutUs() {
  return (
    <div className="container about-page">
      <div className="section-heading">
        <span className="eyebrow">Our Story</span>
        <h1 className="section-title">About Moksha Collections</h1>
      </div>

      <blockquote className="about-quote">
        <p>“From the fluid grace of modern silhouettes to the timeless majesty of handwoven drapes, down to the final touch of pure adornment—we bring centuries of Indian sartorial craft to enhance the innate beauty and quiet royalty of every woman.”</p>
        <footer>— The World of Moksha</footer>
      </blockquote>

      <div className="about-grid">
        <div className="about-media">
          <PhotoFrame src="/assets/hero/DSC_5738.jpg.jpeg" alt="Moksha Collections" priority />
        </div>
        <div className="about-content">
          <h2>Our Vision &amp; Philosophy</h2>
          <p className="about-statement">Three Legendary Houses. One Unrivaled Heritage.<br />Delivered directly to your doorstep.</p>
          <p>
            Moksha was born from a singular belief: that a wardrobe should be an edited treasury, not an accumulation of noise.
            Rooted in the rich cultural legacy of India and curated in Manama for the discerning women of the Gulf and beyond,
            we bring a private collection of masterfully crafted attire and fine adornments.
          </p>
          <p>
            We reject mass production in favor of intention. Ours is a smaller, highly considered house by design—where every
            single arrival earns its place through flawless weave, superior cut, and exceptional finish. From our home in Bahrain,
            we serve clients across the region with a personal WhatsApp concierge, offering private styling guidance and an
            unhurried, royal standard of care.
          </p>
          <a
            href={buildWhatsAppLink('Hello! I have an inquiry regarding Moksha Collections.')}
            target="_blank"
            rel="noreferrer"
            className="btn btn-whatsapp"
          >
            Chat With Our Concierge
          </a>
        </div>
      </div>

      <section className="about-houses" aria-labelledby="about-houses-title">
        <h2 id="about-houses-title">The Three Legendary Houses</h2>
        <div className="about-houses-grid">
          <article>
            <h3>House 1: Moksha Collections</h3>
            <h4>Sartorial Grace &amp; Contemporary Silhouettes</h4>
            <p>Moksha Collections celebrates the seamless harmony between classic Indian aesthetics and modern versatility. Designed for both women and young girls, this house offers an edit of fluid dresses, tailored ensembles, and contemporary Indian silhouettes. Crafted to enhance a woman’s natural poise, each garment moves effortlessly from quiet daily moments to grand celebratory gatherings—offering high style with uncompromising comfort.</p>
          </article>
          <article>
            <h3>House 2: Pallu &amp; Pleats</h3>
            <h4>The Saree Vault: A Legacy Woven in Silk &amp; Grace</h4>
            <p>Pallu &amp; Pleats is a homage to India’s living textile heritage and the timeless art of the drape. We preserve centuries of master weaving through an extraordinary archive: from crisp, breathable daily handloom cottons engineered for the Gulf climate to grand, handwoven Kanjeevaram and Banarasi silks rich with gold Zari. These are not merely sarees, but wearable heirlooms crafted to be draped with pride today and passed down through generations.</p>
          </article>
          <article>
            <h3>House 3: Azhaku</h3>
            <h4>The Sublime Art of Shringara (Jewelry &amp; Essentials)</h4>
            <p>Taking its name from Azhaku—the Tamil word for beauty in its purest, most authentic state—this house honors the ancient Indian ritual of Solah Shringara (the complete art of dressing). We curate everything required to perfect an ensemble: from breathtaking heritage statement neckwear and hand-set earrings down to the most practical finishing touches, including delicate hairpins and safety pins. Every accent is thoughtfully chosen to complete your look with absolute perfection.</p>
          </article>
        </div>
      </section>
    </div>
  )
}
