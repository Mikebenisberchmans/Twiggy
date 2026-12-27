import { useEffect, useRef } from 'react'
import * as THREE from 'three'

const Y0 = -1.43, Y1 = 1.53 // foot and rim of the body
const BODY = [[0, Y0], [0.68, Y0], [0.95, -1.27], [1.32, -0.8], [1.55, -0.33], [1.62, 0.07], [1.56, 0.48], [1.36, 0.82],
  [1.13, 1.07], [1.08, 1.2], [1.12, 1.3], [1.27, 1.35], [1.29, 1.46], [1.2, Y1], [1.07, 1.49], [1.0, 1.3]]
const LID = [[0, 0], [0.9, 0], [1.21, 0.01], [1.27, 0.08], [1.21, 0.15], [1.02, 0.17], [0.92, 0.3], [0.66, 0.5], [0.4, 0.63],
  [0.28, 0.71], [0.27, 0.82], [0.34, 0.87], [0.33, 0.96], [0.25, 1.0], [0.17, 0.96], [0, 0.93]]
// where the falling smoke runs, from under the lid down to the floor
const FALL = [[1.08, 1.6], [1.34, 1.54], [1.38, 1.38], [1.22, 1.14], [1.4, 0.86], [1.67, 0.3], [1.72, -0.2], [1.6, -0.75], [1.5, -1.15], [1.68, -1.4]]
// the carved letters, each in a box 1 wide and 1.6 tall
const LETTERS: Record<string, number[][][]> = {
  F: [[[1, 0], [0.1, 0.08], [0.05, 1.6]], [[0, 0.75], [0.75, 0.7]]],
  O: [[[0.5, 0], [0.1, 0.3], [0, 0.95], [0.3, 1.55], [0.75, 1.5], [1, 0.95], [0.9, 0.3], [0.5, 0]]],
  R: [[[0.05, 1.6], [0.1, 0.05], [0.75, 0], [0.95, 0.35], [0.7, 0.75], [0.1, 0.85]], [[0.4, 0.83], [1, 1.6]]],
  Y: [[[0, 0], [0.5, 0.75], [1, 0]], [[0.5, 0.75], [0.47, 1.6]]],
  U: [[[0, 0], [0.05, 1.2], [0.3, 1.55], [0.7, 1.55], [0.95, 1.2], [1, 0]]],
}

const NOISE = `
  float hash(vec3 p) { p = fract(p * .3183099 + .1); p *= 17.; return fract(p.x * p.y * p.z * (p.x + p.y + p.z)); }
  float noise(vec3 x) {
    vec3 i = floor(x), f = fract(x); f = f * f * (3. - 2. * f);
    return mix(mix(mix(hash(i), hash(i + vec3(1,0,0)), f.x), mix(hash(i + vec3(0,1,0)), hash(i + vec3(1,1,0)), f.x), f.y),
               mix(mix(hash(i + vec3(0,0,1)), hash(i + vec3(1,0,1)), f.x), mix(hash(i + vec3(0,1,1)), hash(i + vec3(1,1,1)), f.x), f.y), f.z);
  }
  float fbm(vec3 p) { float v = 0., a = .5; for (int i = 0; i < 4; i++) { v += a * noise(p); p *= 2.03; a *= .5; } return v; }
`

function skin(body: boolean) {
  const make = () => {
    const c = document.createElement('canvas')
    c.width = 2048; c.height = 1024
    return [c, c.getContext('2d')!] as const
  }
  const [color, g] = make()
  const [height, h] = make()
  g.fillStyle = '#2a2521'; g.fillRect(0, 0, 2048, 1024)
  h.fillStyle = '#808080'; h.fillRect(0, 0, 2048, 1024)
  const dab = (ctx: CanvasRenderingContext2D, fill: string, n: number, w: number, t: number) => {
    ctx.fillStyle = fill
    for (let i = 0; i < n; i++) {
      ctx.beginPath()
      ctx.ellipse(Math.random() * 2048, Math.random() * 1024, Math.random() * w, Math.random() * t, 0, 0, 7)
      ctx.fill()
    }
  }
  dab(g, 'rgba(8,7,6,.10)', 500, 60, 40)
  dab(g, 'rgba(110,84,62,.07)', 350, 45, 30)
  dab(g, 'rgba(165,125,90,.22)', 2600, 4, 3)
  dab(g, 'rgba(190,150,110,.35)', 250, 9, 1.5)
  dab(h, 'rgba(40,40,40,.25)', 1800, 7, 5)
  dab(h, 'rgba(210,210,210,.2)', 1800, 6, 4)
  // wheel-thrown rings
  for (const y of body ? [200, 228, 930] : [230, 330, 450, 560, 700]) {
    for (const [ctx, style, dy] of [[h, '#333', 0], [g, 'rgba(5,4,3,.6)', 0], [g, 'rgba(160,125,95,.25)', 7]] as const) {
      ctx.strokeStyle = style; ctx.lineWidth = 6
      ctx.beginPath(); ctx.moveTo(0, y + dy); ctx.lineTo(2048, y + dy); ctx.stroke()
    }
  }
  if (body) {
    const carve = (ctx: CanvasRenderingContext2D, style: string, width: number, dx: number, dy: number) => {
      ctx.strokeStyle = style; ctx.lineWidth = width; ctx.lineCap = 'round'; ctx.lineJoin = 'round'
      for (const cx of [0, 1024, 2048]) { // 1024 faces the viewer
        let x = cx - 250
        for (const ch of 'FOR YOU') {
          for (const line of LETTERS[ch] ?? []) {
            ctx.beginPath()
            line.forEach(([px, py], i) => ctx[i ? 'lineTo' : 'moveTo'](x + px * 46 + dx, 395 + py * 112 + dy))
            ctx.stroke()
          }
          x += ch === ' ' ? 44 : 76
        }
      }
    }
    carve(g, '#0b0806', 27, -3, -5)
    carve(g, '#b98d68', 19, 1, 2)
    carve(g, '#6e4e37', 8, -1, -3)
    carve(h, '#555', 26, 0, 0)
    carve(h, '#111', 15, 0, 0)
  }
  const map = new THREE.CanvasTexture(color)
  map.colorSpace = THREE.SRGBColorSpace
  map.anisotropy = 8
  return { map, bumpMap: new THREE.CanvasTexture(height) }
}

/** A clay pot: drag to turn it, press to spin it open. While `fresh`, the lid lifts and smoke spills out. */
export function Pot({ fresh, onOpen }: { fresh: boolean; onOpen: () => void }) {
  const host = useRef<HTMLButtonElement>(null)
  const s = useRef({ angle: 0, spin: 0, fresh, x: 0, moved: 0, down: false, busy: false })
  useEffect(() => { s.current.fresh = fresh }, [fresh])

  useEffect(() => {
    let gl: THREE.WebGLRenderer
    try { gl = new THREE.WebGLRenderer({ alpha: true, antialias: true }) } catch { return } // no WebGL: the text button still works
    const W = 150, H = 210
    gl.setPixelRatio(Math.min(devicePixelRatio, 2))
    gl.setSize(W, H)
    gl.toneMapping = THREE.ACESFilmicToneMapping
    host.current!.prepend(gl.domElement)

    const scene = new THREE.Scene()
    const camera = new THREE.PerspectiveCamera(30, W / H, 0.1, 50)
    camera.position.set(0, 2.1, 10.2)
    camera.lookAt(0, 0.5, 0)
    scene.add(new THREE.HemisphereLight(0xd9dde3, 0x1a1512, 1.4))
    const key = new THREE.DirectionalLight(0xfff1e0, 3.2)
    key.position.set(-4, 4, 4)
    const back = new THREE.DirectionalLight(0xbfc8d6, 2.2)
    back.position.set(5, 2, -3)
    scene.add(key, back)

    const smooth = (pts: number[][], n: number) =>
      new THREE.SplineCurve(pts.map(([x, y]) => new THREE.Vector2(x, y))).getSpacedPoints(n)
    // phiStart -PI puts the texture's middle at the front and its seam at the back
    const lathe = (pts: THREE.Vector2[]) => new THREE.LatheGeometry(pts, 96, -Math.PI)
    const clay = (body: boolean) =>
      new THREE.MeshStandardMaterial({ ...skin(body), bumpScale: 2.5, roughness: 0.52, metalness: 0.22, side: THREE.DoubleSide })

    const bodyGeo = lathe(smooth(BODY, 140))
    const pos = bodyGeo.attributes.position, uv = bodyGeo.attributes.uv
    for (let i = 0; i < uv.count; i++) uv.setY(i, (pos.getY(i) - Y0) / (Y1 - Y0)) // texture follows real height
    const body = new THREE.Mesh(bodyGeo, clay(true))
    const lid = new THREE.Mesh(lathe(smooth(LID, 100)), clay(false))
    lid.position.y = Y1
    scene.add(body, lid)

    const uniforms = { time: { value: 0 }, strength: { value: 0 } }
    const smoke = (geo: THREE.BufferGeometry, vertex: string, fragment: string) => {
      const mesh = new THREE.Mesh(geo, new THREE.ShaderMaterial({
        uniforms, transparent: true, depthWrite: false, side: THREE.DoubleSide,
        vertexShader: `uniform float time; varying vec2 vUv; varying vec3 vP;
          void main() { vUv = uv; vec3 q = position; ${vertex} vP = q;
            gl_Position = projectionMatrix * modelViewMatrix * vec4(q, 1.); }`,
        fragmentShader: `uniform float time, strength; varying vec2 vUv; varying vec3 vP; ${NOISE}
          void main() { ${fragment} }`,
      }))
      scene.add(mesh)
      return mesh
    }

    // ribbons pouring from under the lid, hugging the belly and sliding down
    smoke(
      lathe(smooth(FALL, 90)),
      `float a = uv.x * 6.2832;
       q.xz *= 1. + uv.y * (.05 * sin(uv.y * 13. - time * 2.4 + a * 5.) + .03 * sin(a * 9. + time));`,
      `float a = vUv.x * 6.2832, d = vUv.y;
       float warp = fbm(vec3(cos(a) * 3., d * 5. - time * .55, sin(a) * 3.)) - .5;
       float b = a + warp * 1.1 * (.2 + d);
       float wide = fbm(vec3(cos(b) * 4.2, d * 1.6 - time * .4, sin(b) * 4.2));
       float fine = fbm(vec3(cos(b) * 13., d * 4. - time * .9, sin(b) * 13.));
       float ribbon = smoothstep(.48, .74, wide) * (.55 + .9 * fine);
       float lip = (1. - smoothstep(.04, .2, d)) * smoothstep(.3, .65, wide) * .5;
       float front = smoothstep(.72, .97, cos(a - 3.14159)) * smoothstep(.2, .4, d); // keep the words readable
       float alpha = (ribbon + lip) * smoothstep(0., .05, d) * (1. - smoothstep(.85, 1., d)) * (1. - .85 * front);
       gl_FragColor = vec4(mix(vec3(.76, .78, .8), vec3(.55, .57, .62), d), clamp(alpha, 0., .8) * strength);`,
    )

    // fog pooling and creeping outward on the floor
    const floor = smoke(
      new THREE.PlaneGeometry(4.2, 4.2),
      '',
      `vec2 c = vUv * 2. - 1.; float r = length(c);
       vec2 p = c * 3.5 - normalize(c + .001) * time * .25;
       float n = fbm(vec3(p + fbm(vec3(p * 1.7, time * .15)) * 1.6, time * .12));
       float alpha = smoothstep(.38, .72, n) * smoothstep(.3, .6, r) * (1. - smoothstep(.65, 1., r));
       gl_FragColor = vec4(.6, .62, .67, alpha * .85 * strength);`,
    )
    floor.rotation.x = -Math.PI / 2
    floor.position.y = Y0 + 0.08

    // thin wisps drifting up behind the lid, leaning right
    const wisps = smoke(
      new THREE.PlaneGeometry(3.2, 2.8),
      '',
      `vec2 p = vUv; p.x -= p.y * .25;
       float w = fbm(vec3(p * 3. - vec2(0., time * .3), time * .08));
       float n = fbm(vec3(p * vec2(3.5, 2.5) + w * 2.2 - vec2(0., time * .35), time * .1));
       float alpha = pow(1. - abs(n - .5) * 2., 7.) * sin(vUv.x * 3.1416) * sin(vUv.y * 3.1416);
       gl_FragColor = vec4(.68, .7, .72, alpha * .6 * strength);`,
    )
    wisps.position.set(0.25, 1.9, -1.2)

    const calm = matchMedia('(prefers-reduced-motion: reduce)').matches
    const clock = new THREE.Clock()
    let drawn = NaN
    gl.setAnimationLoop(() => {
      const dt = Math.min(clock.getDelta(), 0.05)
      if (document.querySelector('.sheet.open, .chat.voice')) return // covered: draw nothing
      const st = s.current
      st.angle += st.spin
      st.spin *= 0.94
      const target = st.fresh || st.busy ? 1 : 0
      const strength = uniforms.strength.value
      if (!target && strength < 0.01 && st.angle === drawn) return // idle and unmoved
      drawn = st.angle
      uniforms.strength.value = strength + (target - strength) * 0.04
      if (!calm) uniforms.time.value += dt
      const t = uniforms.time.value
      const open = uniforms.strength.value
      body.rotation.y = lid.rotation.y = st.angle
      lid.position.y = Y1 + open * (0.11 + Math.sin(t * 2.3) * 0.015) + (st.busy ? 0.25 : 0)
      lid.rotation.z = open * Math.sin(t * 1.7) * 0.018
      gl.render(scene, camera)
    })
    return () => {
      gl.setAnimationLoop(null)
      scene.traverse((o) => {
        if (!(o instanceof THREE.Mesh)) return
        o.geometry.dispose()
        o.material.map?.dispose()
        o.material.bumpMap?.dispose()
        o.material.dispose()
      })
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
      <span>Suggest<span className="pot-long">ions</span></span>
    </button>
  )
}