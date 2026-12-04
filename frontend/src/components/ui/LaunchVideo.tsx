import { useEffect, useRef, useState } from 'react'
import './LaunchVideo.css'

export default function LaunchVideo({ onClose }: { onClose: () => void }) {
  const overlayRef = useRef<HTMLDivElement>(null)
  const videoRef = useRef<HTMLVideoElement>(null)
  const closeRef = useRef<HTMLButtonElement>(null)
  const [muted, setMuted] = useState(false)
  const [needsPlay, setNeedsPlay] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    const video = videoRef.current
    const overlay = overlayRef.current
    if (!video) return
    let active = true
    const play = async () => {
      try {
        await video.play()
      } catch {
        if (!active) return
        video.muted = true
        setMuted(true)
        try {
          await video.play()
        } catch {
          if (active) setNeedsPlay(true)
        }
      }
    }
    void play()
    closeRef.current?.focus()
    const previousOverflow = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    return () => {
      active = false
      document.body.style.overflow = previousOverflow
      video.pause()
      if (document.fullscreenElement === overlay) {
        void document.exitFullscreen().catch((reason: unknown) => console.error('Could not exit fullscreen', reason))
      }
    }
  }, [])

  const enableSound = async () => {
    const video = videoRef.current
    if (!video) return
    video.muted = false
    try {
      await video.play()
      setMuted(false)
      setNeedsPlay(false)
      setError(null)
    } catch {
      video.muted = true
      setMuted(true)
      setError('Could not play with sound. Please try again.')
    }
  }

  const enterFullscreen = async () => {
    try {
      if (!overlayRef.current?.requestFullscreen) throw new Error('Fullscreen is not supported')
      await overlayRef.current.requestFullscreen()
      setError(null)
    } catch {
      setError('Fullscreen is unavailable. The video is still displayed across the page.')
    }
  }

  return (
    <div
      ref={overlayRef}
      className="launch-video"
      role="dialog"
      aria-modal="true"
      aria-label="Moksha Collections launch video"
      onKeyDown={(event) => { if (event.key === 'Escape') onClose() }}
    >
      <video
        ref={videoRef}
        src="/assets/video/moksha-launch-extended-landscape.mp4"
        loop
        playsInline
        preload="auto"
        aria-label="Moksha Collections launch showcase"
        onError={() => setError('Could not load the launch video. Please close it and continue browsing.')}
      />
      <div className="launch-video-controls">
        {(muted || needsPlay) && <button type="button" onClick={() => void enableSound()}>Play with sound</button>}
        <button type="button" onClick={() => void enterFullscreen()}>Fullscreen</button>
        <button ref={closeRef} type="button" onClick={onClose}>Close video</button>
      </div>
      {error && <p className="launch-video-error" role="alert">{error}</p>}
    </div>
  )
}
