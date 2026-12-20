import { useEffect, useRef, useState } from "react";
import * as THREE from "three";
import { OrbitControls } from "three/examples/jsm/controls/OrbitControls.js";
import { kindStyle } from "@/lib/utils";
import type { GraphEdge, GraphNode } from "@/types";

interface EntityGraph3DProps {
  nodes: GraphNode[];
  edges: GraphEdge[];
  onSelectNode: (iri: string) => void;
}

/**
 * Interactive 3D mini Knowledge Graph rendered with Three.js + OrbitControls.
 * Hover to inspect node labels; click any neighbor node to traverse the graph.
 */
export function EntityGraph3D({ nodes, edges, onSelectNode }: EntityGraph3DProps) {
  const hostRef = useRef<HTMLDivElement>(null);
  const [hovered, setHovered] = useState<{ label: string; kind: string; x: number; y: number } | null>(null);
  const onSelectRef = useRef(onSelectNode);
  onSelectRef.current = onSelectNode;

  useEffect(() => {
    const container = hostRef.current;
    if (!container || nodes.length === 0) return;

    const width = container.clientWidth || 340;
    const height = container.clientHeight || 280;

    const scene = new THREE.Scene();
    const camera = new THREE.PerspectiveCamera(48, width / height, 0.1, 100);
    camera.position.set(0, 2.2, 8.2);

    const renderer = new THREE.WebGLRenderer({
      antialias: true,
      alpha: true,
      preserveDrawingBuffer: true,
    });
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    renderer.setSize(width, height);
    renderer.domElement.style.cursor = "grab";
    container.appendChild(renderer.domElement);

    const controls = new OrbitControls(camera, renderer.domElement);
    controls.enableDamping = true;
    controls.dampingFactor = 0.06;
    controls.enablePan = false;
    controls.minDistance = 4;
    controls.maxDistance = 16;
    controls.autoRotate = true;
    controls.autoRotateSpeed = 0.7;

    // Soft lighting
    const ambient = new THREE.AmbientLight(0xffffff, 0.85);
    scene.add(ambient);
    const keyLight = new THREE.DirectionalLight(0xffffff, 0.75);
    keyLight.position.set(5, 8, 6);
    scene.add(keyLight);

    // Position center node at origin, neighbors on a Fibonacci sphere
    const posMap = new Map<string, THREE.Vector3>();
    const nonCenter = nodes.filter((n) => !n.is_center);
    const centerNode = nodes.find((n) => n.is_center);
    if (centerNode) posMap.set(centerNode.id, new THREE.Vector3(0, 0, 0));

    const count = nonCenter.length;
    const goldenAngle = Math.PI * (3 - Math.sqrt(5));
    nonCenter.forEach((n, i) => {
      const y = count === 1 ? 0 : 1 - (i / Math.max(1, count - 1)) * 2;
      const r = Math.sqrt(Math.max(0, 1 - y * y));
      const theta = goldenAngle * i;
      const radius = 3.2 + (i % 3) * 0.45;
      posMap.set(n.id, new THREE.Vector3(Math.cos(theta) * r * radius, y * radius * 0.85, Math.sin(theta) * r * radius));
    });

    // Draw edges
    const outPositions: number[] = [];
    const inPositions: number[] = [];
    for (const e of edges) {
      const s = posMap.get(e.source);
      const t = posMap.get(e.target);
      if (!s || !t) continue;
      if (e.direction === "out") {
        outPositions.push(s.x, s.y, s.z, t.x, t.y, t.z);
      } else {
        inPositions.push(s.x, s.y, s.z, t.x, t.y, t.z);
      }
    }

    const disposables: Array<{ dispose: () => void }> = [];
    if (outPositions.length > 0) {
      const g = new THREE.BufferGeometry();
      g.setAttribute("position", new THREE.Float32BufferAttribute(outPositions, 3));
      const m = new THREE.LineBasicMaterial({ color: 0xd97706, transparent: true, opacity: 0.48 });
      scene.add(new THREE.LineSegments(g, m));
      disposables.push(g, m);
    }
    if (inPositions.length > 0) {
      const g = new THREE.BufferGeometry();
      g.setAttribute("position", new THREE.Float32BufferAttribute(inPositions, 3));
      const m = new THREE.LineBasicMaterial({ color: 0x64748b, transparent: true, opacity: 0.35 });
      scene.add(new THREE.LineSegments(g, m));
      disposables.push(g, m);
    }

    // Draw node spheres + enlarged invisible hit spheres for forgiving hover/click HCI
    const centerGeom = new THREE.SphereGeometry(0.42, 24, 24);
    const leafGeom = new THREE.SphereGeometry(0.24, 18, 18);
    const hitGeom = new THREE.SphereGeometry(0.54, 12, 12);
    const hitMat = new THREE.MeshBasicMaterial({ visible: false });
    disposables.push(centerGeom, leafGeom, hitGeom, hitMat);

    const hitTargets: THREE.Mesh[] = [];
    const meshNodeMap = new Map<THREE.Object3D, GraphNode>();

    for (const n of nodes) {
      const pos = posMap.get(n.id);
      if (!pos) continue;
      const colorHex = n.is_center ? 0x0f172a : kindStyle(n.kind).hex;
      const mat = new THREE.MeshStandardMaterial({
        color: colorHex,
        roughness: 0.35,
        metalness: 0.1,
      });
      disposables.push(mat);
      const mesh = new THREE.Mesh(n.is_center ? centerGeom : leafGeom, mat);
      mesh.position.copy(pos);
      scene.add(mesh);

      const hitMesh = new THREE.Mesh(hitGeom, hitMat);
      hitMesh.position.copy(pos);
      scene.add(hitMesh);
      hitTargets.push(hitMesh);
      meshNodeMap.set(hitMesh, n);
    }

    // Halo ring around center node
    if (centerNode) {
      const ringGeom = new THREE.TorusGeometry(0.62, 0.025, 10, 48);
      const ringMat = new THREE.MeshBasicMaterial({ color: 0xd97706, transparent: true, opacity: 0.7 });
      const ring = new THREE.Mesh(ringGeom, ringMat);
      ring.rotation.x = Math.PI / 2.2;
      scene.add(ring);
      disposables.push(ringGeom, ringMat);
    }

    // Pointer hover + click raycasting
    const raycaster = new THREE.Raycaster();
    const pointer = new THREE.Vector2();
    let downPos = { x: 0, y: 0 };

    const updatePointer = (e: PointerEvent) => {
      const rect = renderer.domElement.getBoundingClientRect();
      pointer.x = ((e.clientX - rect.left) / rect.width) * 2 - 1;
      pointer.y = -((e.clientY - rect.top) / rect.height) * 2 + 1;
      return rect;
    };

    const onMove = (e: PointerEvent) => {
      const rect = updatePointer(e);
      raycaster.setFromCamera(pointer, camera);
      const hits = raycaster.intersectObjects(hitTargets, false);
      if (hits.length > 0) {
        const node = meshNodeMap.get(hits[0].object);
        if (node) {
          renderer.domElement.style.cursor = node.is_center ? "grab" : "pointer";
          setHovered({
            label: node.label,
            kind: node.kind,
            x: e.clientX - rect.left,
            y: e.clientY - rect.top,
          });
          return;
        }
      }
      renderer.domElement.style.cursor = "grab";
      setHovered(null);
    };

    const onDown = (e: PointerEvent) => {
      downPos = { x: e.clientX, y: e.clientY };
      controls.autoRotate = false;
    };

    const onUp = (e: PointerEvent) => {
      const dist = Math.hypot(e.clientX - downPos.x, e.clientY - downPos.y);
      if (dist > 5) return; // dragged, not clicked
      updatePointer(e);
      raycaster.setFromCamera(pointer, camera);
      const hits = raycaster.intersectObjects(hitTargets, false);
      if (hits.length > 0) {
        const node = meshNodeMap.get(hits[0].object);
        if (node && !node.is_center) {
          onSelectRef.current(node.id);
        }
      }
    };

    renderer.domElement.addEventListener("pointermove", onMove);
    renderer.domElement.addEventListener("pointerdown", onDown);
    renderer.domElement.addEventListener("pointerup", onUp);
    renderer.domElement.addEventListener("pointerleave", () => setHovered(null));

    const ro = new ResizeObserver(() => {
      if (!container) return;
      const w = container.clientWidth || 340;
      const h = container.clientHeight || 280;
      camera.aspect = w / h;
      camera.updateProjectionMatrix();
      renderer.setSize(w, h);
    });
    ro.observe(container);

    let rafId = 0;
    const animate = () => {
      rafId = requestAnimationFrame(animate);
      controls.update();
      renderer.render(scene, camera);
    };
    animate();

    return () => {
      cancelAnimationFrame(rafId);
      ro.disconnect();
      controls.dispose();
      renderer.domElement.removeEventListener("pointermove", onMove);
      renderer.domElement.removeEventListener("pointerdown", onDown);
      renderer.domElement.removeEventListener("pointerup", onUp);
      disposables.forEach((d) => d.dispose());
      renderer.dispose();
      if (renderer.domElement.parentNode === container) {
        container.removeChild(renderer.domElement);
      }
    };
  }, [nodes, edges]);

  return (
    <div className="overflow-hidden rounded-lg border border-slate-200 bg-gradient-to-b from-slate-50 to-white">
      <div className="relative h-[260px] w-full">
        <div ref={hostRef} className="h-full w-full" />
        {hovered && (
          <div
            className="pointer-events-none absolute z-20 max-w-[210px] -translate-x-1/2 -translate-y-full rounded-md bg-slate-900 px-2 py-1 text-[11px] text-white shadow-md"
            style={{ left: hovered.x, top: Math.max(28, hovered.y - 10) }}
          >
            <div className="truncate font-medium">{hovered.label}</div>
            <div className="text-[10px] text-slate-300">{hovered.kind}</div>
          </div>
        )}
      </div>
      <div className="flex items-center justify-between border-t border-slate-100 bg-slate-50/70 px-3 py-1.5 text-[10px] text-slate-500">
        <div className="flex items-center gap-3">
          <span className="inline-flex items-center gap-1">
            <span className="h-1.5 w-3 rounded-full bg-amber-600/75" /> outgoing
          </span>
          <span className="inline-flex items-center gap-1">
            <span className="h-1.5 w-3 rounded-full bg-slate-400/75" /> incoming
          </span>
        </div>
        <span className="text-slate-400">Drag to orbit · Click node</span>
      </div>
    </div>
  );
}
