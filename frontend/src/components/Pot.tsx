import { useEffect, useRef } from 'react'
import * as THREE from 'three'

/** A clay pot: drag to turn it, press to spin it open. It smokes while `fresh`. */
export function Pot({ fresh, onOpen }: { fresh: boolean; onOpen: () => void }) {
  const host = useRef<HTMLButtonElement>(null)
  const s = useRef({ angle: 0, spin: 0, fresh, x: 0, moved: 0, down: false, busy: false })
  useEffect(() => { s.current.fresh = fresh }, [fresh])

  useEffect(() => {
    let gl: THREE.WebGLRenderer
    try { gl = new THREE.WebGLRenderer({ alpha: true, antialias: true }) } catch { return } // no WebGL: the text button still works
    const W = 150, H = 210
    gl.setSize(W, H)
    gl.setPixelRatio(Math.min(devicePixelRatio, 2))
    host.current!.prepend(gl.domElement)
    const scene = new THREE.Scene()
    const camera = new THREE.PerspectiveCamera(32, W / H, 0.1, 50)
    camera.position.set(0, 2.2, 8)
    camera.lookAt(0, 0.5, 0)
    scene.add(new THREE.HemisphereLight(0xfff4e6, 0x302820, 2.2))
    const sun = new THREE.DirectionalLight(0xffffff, 2.5)
    sun.position.set(-3, 4, 5)
    scene.add(sun)

    const skin = document.createElement('canvas')
    skin.width = 1024; skin.height = 512
    const g = skin.getContext('2d')!
    g.fillStyle = '#2b2521'; g.fillRect(0, 0, 1024, 512)
    for (let i = 0; i < 2500; i++) {
      g.fillStyle = `rgba(150,115,85,${Math.random() * 0.18})`
      g.fillRect(Math.random() * 1024, Math.random() * 512, 3, 2)
    }
    g.fillStyle = '#c59a73'; g.font = 'bold 66px cursive'; g.textAlign = 'center'
    for (const x of [0, 512, 1024]) g.fillText('FOR YOU', x, 290)
    const map = new THREE.CanvasTexture(skin)
    map.colorSpace = THREE.SRGBColorSpace
    const clay = new THREE.MeshStandardMaterial({ map, roughness: 0.6, metalness: 0.15, side: THREE.DoubleSide })
    const lathe = (pts: number[][]) =>
      new THREE.Mesh(new THREE.LatheGeometry(pts.map(([x, y]) => new THREE.Vector2(x, y)), 64), clay)
    const pot = new THREE.Group()
    pot.add(
      lathe([[0, -1.2], [0.75, -1.18], [1.25, -0.6], [1.35, 0], [1.15, 0.65], [0.85, 0.95], [0.98, 1.1]]),
      lathe([[1.08, 1.13], [1.05, 1.22], [0.6, 1.48], [0.22, 1.56], [0.2, 1.72], [0.3, 1.8], [0, 1.82]]),
    )
    scene.add(pot)

    const puff = document.createElement('canvas')
    puff.width = puff.height = 64
    const p = puff.getContext('2d')!
    const fade = p.createRadialGradient(32, 32, 0, 32, 32, 32)
    fade.addColorStop(0, 'rgba(150,145,140,.9)'); fade.addColorStop(1, 'rgba(150,145,140,0)')
    p.fillStyle = fade; p.fillRect(0, 0, 64, 64)
    const tex = new THREE.CanvasTexture(puff)
    const smoke = Array.from({ length: 28 }, (_, i) => {
      const m = new THREE.Sprite(new THREE.SpriteMaterial({ map: tex, transparent: true, depthWrite: false, opacity: 0 }))
      scene.add(m)
      return { m, t: i / 28 }
    })

    const calm = matchMedia('(prefers-reduced-motion: reduce)').matches
    let strength = 0
    let drawn = NaN
    gl.setAnimationLoop(() => {
      if (document.querySelector('.sheet.open, .chat.voice')) return // covered: draw nothing
      const st = s.current
      st.angle += st.spin
      st.spin *= 0.94
      pot.rotation.y = st.angle
      if (!st.fresh && !st.busy && strength < 0.01 && st.angle === drawn) return // idle and unmoved
      drawn = st.angle
      strength += ((st.fresh || st.busy ? 1 : 0) - strength) * 0.04
      for (const [i, q] of smoke.entries()) {
        if (!calm) q.t = (q.t + 0.004) % 1
        q.m.position.set(Math.sin(q.t * 7 + i) * (0.2 + q.t * 0.7) + (i % 2 ? 0.8 : -0.8) * (1 - q.t), 1.1 + q.t * 2, 0.4)
        q.m.scale.setScalar(0.35 + q.t * 1.1)
        q.m.material.opacity = Math.sin(q.t * Math.PI) * 0.55 * strength
      }
      gl.render(scene, camera)
    })
    return () => {
      gl.setAnimationLoop(null)
      gl.dispose()
      gl.domElement.remove()
    }
  }, [])

  return (
    <button
      ref={host}
      className={`pot ${fresh ? 'fresh' : ''}`}
      aria-label={fresh ? 'Open new suggestions' : 'Open suggestions'}
      onPointerDown={(e) => {
        Object.assign(s.current, { down: true, x: e.clientX, moved: 0 })
        e.currentTarget.setPointerCapture?.(e.pointerId)
      }}
      onPointerMove={(e) => {
        const st = s.current
        if (!st.down) return
        const dx = e.clientX - st.x
        st.x = e.clientX
        st.moved += Math.abs(dx)
        st.angle += dx * 0.025
      }}
      onPointerUp={() => { s.current.down = false }}
      onPointerCancel={() => { s.current.down = false }}
      onKeyDown={(e) => {
        if (e.key === 'ArrowLeft') s.current.angle -= 0.3
        if (e.key === 'ArrowRight') s.current.angle += 0.3
      }}
      onClick={(e) => {
        const st = s.current
        if (st.busy || (e.detail > 0 && st.moved > 6)) return // that was a drag
        st.busy = true
        st.spin = 0.4
        setTimeout(() => { st.busy = false; onOpen() }, 750)
      }}
    >
      <span>Suggestions</span>
    </button>
  )
}
