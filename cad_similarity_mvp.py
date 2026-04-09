#!/usr/bin/env python3
"""CAD similarity retrieval MVP based on FreeCAD geometry features."""

from __future__ import annotations

import argparse
import json
import logging
import math
import statistics
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

try:
    import FreeCAD as App
    import Part
except Exception:
    print("[ERROR] 无法导入 FreeCAD/Part，请用 FreeCADCmd 运行。", file=sys.stderr)
    raise

try:
    import numpy as np
except Exception:
    np = None

try:
    import faiss
except Exception:
    faiss = None

SUPPORTED_EXTS = {".step", ".stp", ".brep", ".brp", ".fcstd"}
EPS = 1e-9
DIM_REF_MM = 1000.0

FEATURE_ORDER = [
    "bbox_l_abs",
    "bbox_m_abs",
    "bbox_s_abs",
    "aspect_lm",
    "aspect_ms",
    "aspect_ls",
    "diag_abs",
    "volume_norm",
    "area_norm",
    "compactness",
    "surface_to_volume",
    "face_density",
    "edge_density",
    "num_solids_norm",
    "num_shells_norm",
    "num_faces_norm",
    "num_edges_norm",
    "num_vertices_norm",
    "face_plane_ratio",
    "face_cylinder_ratio",
    "face_cone_ratio",
    "face_sphere_ratio",
    "face_torus_ratio",
    "face_bspline_ratio",
    "face_other_ratio",
    "edge_line_ratio",
    "edge_circle_ratio",
    "edge_ellipse_ratio",
    "edge_bspline_ratio",
    "edge_other_ratio",
    "small_cylinder_face_ratio",
    "through_hole_like_count_norm",
    "blind_hole_like_count_norm",
    "cyl_radius_mean_norm",
    "cyl_radius_std_norm",
    "face_area_mean_norm",
    "face_area_std_norm",
    "edge_length_mean_norm",
    "edge_length_std_norm",
    "axis_aligned_planar_ratio",
    "repeated_cyl_radius_score",
    "com_offset_l",
    "com_offset_m",
    "com_offset_s",
    "com_offset_norm",
    "inertia_l_norm",
    "inertia_m_norm",
    "inertia_s_norm",
]

DEFAULT_WEIGHTS = {
    "vector": 0.66,
    "size": 0.10,
    "hole": 0.06,
    "repeat": 0.03,
    "face_penalty": 0.05,
    "complexity_penalty": 0.04,
    "aspect_penalty": 0.12,
    "type_bonus": 0.04,
    "type_penalty": 0.08,
    "com_penalty": 0.10,
    "inertia_penalty": 0.10,
}
STRICT_WEIGHTS = {
    "vector": 0.56,
    "size": 0.06,
    "hole": 0.03,
    "repeat": 0.02,
    "face_penalty": 0.05,
    "complexity_penalty": 0.05,
    "aspect_penalty": 0.35,
    "type_bonus": 0.02,
    "type_penalty": 0.12,
    "com_penalty": 0.14,
    "inertia_penalty": 0.14,
}

@dataclass
class PartRecord:
    file: str
    feature_vector: List[float]
    feature_map: Dict[str, float]
    metadata: Dict[str, object]

def setup_logging(verbose=False):
    logging.basicConfig(level=logging.DEBUG if verbose else logging.INFO, format="[%(levelname)s] %(message)s")

def safe_div(a,b,default=0.0):
    return default if abs(b) < EPS else a/b

def clamp01(x): return max(0.0, min(1.0, x))
def log1p_norm(x, scale=1.0): return 0.0 if x <= 0 else math.log1p(x)/(math.log1p(x)+scale)
def round6(x): return round(float(x), 6)

def unit_vector(vec):
    n = math.sqrt(sum(v*v for v in vec))
    return [0.0 for _ in vec] if n < EPS else [v/n for v in vec]

def cosine_similarity(a,b):
    na = math.sqrt(sum(x*x for x in a)); nb = math.sqrt(sum(y*y for y in b))
    return 0.0 if na < EPS or nb < EPS else sum(x*y for x,y in zip(a,b))/(na*nb)

def iter_cad_files(root: Path) -> Iterable[Path]:
    for path in root.rglob("*"):
        if path.is_file() and path.suffix.lower() in SUPPORTED_EXTS:
            yield path

def load_shape(file_path: Path):
    ext = file_path.suffix.lower()
    if ext in {".step",".stp",".brep",".brp"}:
        shape = Part.Shape(); shape.read(str(file_path))
        if shape.isNull(): raise ValueError(f"读取失败或空 Shape: {file_path}")
        return shape
    if ext == ".fcstd":
        doc = App.openDocument(str(file_path))
        try:
            shapes = []
            for obj in doc.Objects:
                if hasattr(obj, "Shape"):
                    shp = obj.Shape
                    if shp and not shp.isNull(): shapes.append(shp)
            if not shapes: raise ValueError(f"FCStd 中未找到有效 Shape: {file_path}")
            return shapes[0].copy() if len(shapes) == 1 else Part.makeCompound(shapes)
        finally:
            App.closeDocument(doc.Name)
    raise ValueError(f"不支持的文件格式: {file_path}")

def classify_face(face):
    try: name = face.Surface.__class__.__name__.lower()
    except Exception: return "other"
    if "plane" in name: return "plane"
    if "cylinder" in name: return "cylinder"
    if "cone" in name: return "cone"
    if "sphere" in name: return "sphere"
    if "torus" in name: return "torus"
    if "bspline" in name or "bezier" in name: return "bspline"
    return "other"

def classify_edge(edge):
    try: name = edge.Curve.__class__.__name__.lower()
    except Exception: return "other"
    if "line" in name: return "line"
    if "circle" in name: return "circle"
    if "ellipse" in name: return "ellipse"
    if "bspline" in name or "bezier" in name: return "bspline"
    return "other"

def abs_dim_feature(x: float, ref: float = DIM_REF_MM) -> float:
    # 这里不再按自身包围盒做归一化，而是保留“绝对尺寸”的信息。
    # 为了让向量数值稳定，只做固定参考尺度的对数压缩。
    return min(math.log1p(max(x, 0.0)) / math.log1p(ref), 1.0)

def get_bbox_features(shape):
    bb = shape.BoundBox
    dims = sorted([max(bb.XLength, EPS), max(bb.YLength, EPS), max(bb.ZLength, EPS)], reverse=True)
    l,m,s = dims
    diag = math.sqrt(l*l+m*m+s*s)
    return {
        "bbox_l": l,
        "bbox_m": m,
        "bbox_s": s,
        "bbox_l_abs": abs_dim_feature(l),
        "bbox_m_abs": abs_dim_feature(m),
        "bbox_s_abs": abs_dim_feature(s),
        "aspect_lm": safe_div(l, m),
        "aspect_ms": safe_div(m, s),
        "aspect_ls": safe_div(l, s),
        "diag": diag,
        "diag_abs": abs_dim_feature(diag),
    }

def get_basic_topology(shape):
    ns, nsh, nf, ne, nv = len(shape.Solids), len(shape.Shells), len(shape.Faces), len(shape.Edges), len(shape.Vertexes)
    return {"num_solids":ns,"num_shells":nsh,"num_faces":nf,"num_edges":ne,"num_vertices":nv,"num_solids_norm":log1p_norm(ns,1.5),"num_shells_norm":log1p_norm(nsh,1.5),"num_faces_norm":log1p_norm(nf,1.5),"num_edges_norm":log1p_norm(ne,1.5),"num_vertices_norm":log1p_norm(nv,1.5)}

def is_axis_aligned(vec):
    try: x,y,z = abs(vec.x), abs(vec.y), abs(vec.z)
    except Exception: return False
    return max(x,y,z) > 0.98

def classify_shape_family(bbox, volume_fill, axis_planar_ratio):
    l,m,s = bbox["bbox_l"], bbox["bbox_m"], bbox["bbox_s"]
    if max(abs(safe_div(l,m,999)-1.0), abs(safe_div(m,s,999)-1.0)) < 0.08: return "cube_like"
    if safe_div(s,l,0.0) < 0.18: return "plate_like"
    if safe_div(m,l,0.0) < 0.35 and safe_div(s,l,0.0) < 0.35: return "rod_like"
    if volume_fill < 0.25 and axis_planar_ratio > 0.4: return "shell_like"
    return "block_like"

def get_mass_properties(shape, bbox):
    # 质量中心与惯性矩特征。优先使用零件自身的矩性质，不依赖外部装配坐标。
    try:
        com = shape.CenterOfMass
    except Exception:
        com = None

    bb = shape.BoundBox
    cx = (bb.XMin + bb.XMax) / 2.0
    cy = (bb.YMin + bb.YMax) / 2.0
    cz = (bb.ZMin + bb.ZMax) / 2.0

    # 先在原始 XYZ 下算相对偏移，再按包围盒长中短轴重排序，减少姿态差异影响。
    if com is not None:
        dx = safe_div(com.x - cx, max(bb.XLength, EPS), 0.0)
        dy = safe_div(com.y - cy, max(bb.YLength, EPS), 0.0)
        dz = safe_div(com.z - cz, max(bb.ZLength, EPS), 0.0)
    else:
        dx = dy = dz = 0.0

    com_sorted = sorted([abs(dx), abs(dy), abs(dz)], reverse=True)
    com_l, com_m, com_s = com_sorted
    com_norm = math.sqrt(dx*dx + dy*dy + dz*dz)

    # 惯性主值：使用主惯量，更接近“质量分布形状”
    inertia_vals = [0.0, 0.0, 0.0]
    try:
        mp = shape.MatrixOfInertia
        # 对称 3x3 矩阵主值
        if np is not None:
            mat = np.array([
                [float(mp.A11), float(mp.A12), float(mp.A13)],
                [float(mp.A21), float(mp.A22), float(mp.A23)],
                [float(mp.A31), float(mp.A32), float(mp.A33)],
            ], dtype="float64")
            eigvals = np.linalg.eigvalsh(mat)
            inertia_vals = sorted([max(float(v), 0.0) for v in eigvals], reverse=True)
        else:
            # 无 numpy 时回退为对角项近似
            inertia_vals = sorted([max(float(mp.A11),0.0), max(float(mp.A22),0.0), max(float(mp.A33),0.0)], reverse=True)
    except Exception:
        pass

    diag = max(bbox["diag"], EPS)
    volume = abs(getattr(shape, "Volume", 0.0) or 0.0)
    mass_ref = max(volume * diag * diag, EPS)
    inertia_l = min(inertia_vals[0] / mass_ref, 1.0)
    inertia_m = min(inertia_vals[1] / mass_ref, 1.0)
    inertia_s = min(inertia_vals[2] / mass_ref, 1.0)

    return {
        "com_offset_l": round6(min(com_l, 1.0)),
        "com_offset_m": round6(min(com_m, 1.0)),
        "com_offset_s": round6(min(com_s, 1.0)),
        "com_offset_norm": round6(min(com_norm, 1.0)),
        "com_xyz_raw": [round6(dx), round6(dy), round6(dz)],
        "inertia_l_norm": round6(inertia_l),
        "inertia_m_norm": round6(inertia_m),
        "inertia_s_norm": round6(inertia_s),
        "inertia_principal_raw": [round6(v) for v in inertia_vals],
    }

def extract_engineering_features(shape):
    shape = shape.copy()
    if shape.isNull(): raise ValueError("Shape 为空")
    bbox = get_bbox_features(shape); topo = get_basic_topology(shape)
    volume = abs(getattr(shape, "Volume", 0.0) or 0.0); area = abs(getattr(shape, "Area", 0.0) or 0.0)
    diag = max(bbox["diag"], EPS); bbox_vol = max(bbox["bbox_l"]*bbox["bbox_m"]*bbox["bbox_s"], EPS)
    compactness = max(0.0, (36.0*math.pi*(volume**2))/(area**3)) if area > EPS else 0.0
    surface_to_volume = safe_div(area, volume, 0.0); face_density = safe_div(topo["num_faces"], area, 0.0); edge_density = safe_div(topo["num_edges"], area, 0.0)
    face_counts = {k:0 for k in ["plane","cylinder","cone","sphere","torus","bspline","other"]}
    edge_counts = {k:0 for k in ["line","circle","ellipse","bspline","other"]}
    cyl_radii=[]; face_areas=[]; edge_lengths=[]; small_cylinder_faces=0; axis_aligned_planar=0; through_hole_like_count=0; blind_hole_like_count=0
    for face in shape.Faces:
        ft = classify_face(face); face_counts[ft]+=1; face_areas.append(abs(getattr(face,"Area",0.0) or 0.0))
        if ft == "plane":
            try:
                if is_axis_aligned(face.normalAt(0.5,0.5)): axis_aligned_planar += 1
            except Exception:
                pass
        if ft == "cylinder":
            try:
                r = abs(float(face.Surface.Radius)); cyl_radii.append(r)
                if r < 0.08*max(bbox["bbox_l"], EPS): small_cylinder_faces += 1
                u0,u1,v0,v1 = face.ParameterRange; cyl_height = abs(v1-v0)
                if r < 0.08*bbox["bbox_l"]:
                    if cyl_height > 0.25*bbox["bbox_s"]: through_hole_like_count += 1
                    else: blind_hole_like_count += 1
            except Exception:
                pass
    for edge in shape.Edges:
        et = classify_edge(edge); edge_counts[et]+=1
        try: edge_lengths.append(abs(float(edge.Length)))
        except Exception: pass
    num_faces = max(topo["num_faces"],1); num_edges = max(topo["num_edges"],1)
    repeated_cyl_radius_score = 0.0
    if cyl_radii:
        freq={}
        for r in [round(r,3) for r in cyl_radii]: freq[r]=freq.get(r,0)+1
        repeated_cyl_radius_score = safe_div(sum(v for v in freq.values() if v >= 2), len(cyl_radii), 0.0)
    volume_fill = clamp01(volume/bbox_vol); axis_aligned_planar_ratio = axis_aligned_planar/num_faces; shape_family = classify_shape_family(bbox, volume_fill, axis_aligned_planar_ratio)
    mass_props = get_mass_properties(shape, bbox)
    feature_map = {
        "bbox_l_abs":round6(bbox["bbox_l_abs"]), "bbox_m_abs":round6(bbox["bbox_m_abs"]), "bbox_s_abs":round6(bbox["bbox_s_abs"]),
        "aspect_lm":round6(min(bbox["aspect_lm"]/20.0,1.0)), "aspect_ms":round6(min(bbox["aspect_ms"]/20.0,1.0)), "aspect_ls":round6(min(bbox["aspect_ls"]/20.0,1.0)),
        "diag_abs":round6(bbox["diag_abs"]), "volume_norm":round6(volume_fill), "area_norm":round6(clamp01(area/max(diag*diag, EPS))), "compactness":round6(clamp01(compactness)),
        "surface_to_volume":round6(min(surface_to_volume/10.0,1.0)), "face_density":round6(min(face_density*100.0,1.0)), "edge_density":round6(min(edge_density*100.0,1.0)),
        "num_solids_norm":round6(topo["num_solids_norm"]), "num_shells_norm":round6(topo["num_shells_norm"]), "num_faces_norm":round6(topo["num_faces_norm"]), "num_edges_norm":round6(topo["num_edges_norm"]), "num_vertices_norm":round6(topo["num_vertices_norm"]),
        "face_plane_ratio":round6(face_counts["plane"]/num_faces), "face_cylinder_ratio":round6(face_counts["cylinder"]/num_faces), "face_cone_ratio":round6(face_counts["cone"]/num_faces), "face_sphere_ratio":round6(face_counts["sphere"]/num_faces), "face_torus_ratio":round6(face_counts["torus"]/num_faces), "face_bspline_ratio":round6(face_counts["bspline"]/num_faces), "face_other_ratio":round6(face_counts["other"]/num_faces),
        "edge_line_ratio":round6(edge_counts["line"]/num_edges), "edge_circle_ratio":round6(edge_counts["circle"]/num_edges), "edge_ellipse_ratio":round6(edge_counts["ellipse"]/num_edges), "edge_bspline_ratio":round6(edge_counts["bspline"]/num_edges), "edge_other_ratio":round6(edge_counts["other"]/num_edges),
        "small_cylinder_face_ratio":round6(small_cylinder_faces/num_faces), "through_hole_like_count_norm":round6(log1p_norm(through_hole_like_count,1.2)), "blind_hole_like_count_norm":round6(log1p_norm(blind_hole_like_count,1.2)),
        "cyl_radius_mean_norm":round6(min((statistics.mean(cyl_radii) if cyl_radii else 0.0)/diag,1.0)), "cyl_radius_std_norm":round6(min((statistics.pstdev(cyl_radii) if len(cyl_radii)>=2 else 0.0)/diag,1.0)),
        "face_area_mean_norm":round6(min((statistics.mean(face_areas) if face_areas else 0.0)/max(area,EPS),1.0)), "face_area_std_norm":round6(min((statistics.pstdev(face_areas) if len(face_areas)>=2 else 0.0)/max(area,EPS),1.0)),
        "edge_length_mean_norm":round6(min((statistics.mean(edge_lengths) if edge_lengths else 0.0)/diag,1.0)), "edge_length_std_norm":round6(min((statistics.pstdev(edge_lengths) if len(edge_lengths)>=2 else 0.0)/diag,1.0)),
        "axis_aligned_planar_ratio":round6(axis_aligned_planar_ratio), "repeated_cyl_radius_score":round6(repeated_cyl_radius_score),
        "com_offset_l": mass_props["com_offset_l"], "com_offset_m": mass_props["com_offset_m"], "com_offset_s": mass_props["com_offset_s"], "com_offset_norm": mass_props["com_offset_norm"],
        "inertia_l_norm": mass_props["inertia_l_norm"], "inertia_m_norm": mass_props["inertia_m_norm"], "inertia_s_norm": mass_props["inertia_s_norm"],
    }
    metadata = {"bbox":{"l":round6(bbox["bbox_l"]),"m":round6(bbox["bbox_m"]),"s":round6(bbox["bbox_s"]),"diag":round6(bbox["diag"])},"volume":round6(volume),"area":round6(area),"shape_family":shape_family,"counts":{"solids":topo["num_solids"],"shells":topo["num_shells"],"faces":topo["num_faces"],"edges":topo["num_edges"],"vertices":topo["num_vertices"]},"face_counts":face_counts,"edge_counts":edge_counts,"cyl_radius_stats":{"count":len(cyl_radii),"mean":round6(statistics.mean(cyl_radii) if cyl_radii else 0.0),"std":round6(statistics.pstdev(cyl_radii) if len(cyl_radii)>=2 else 0.0)},"hole_like":{"through":through_hole_like_count,"blind":blind_hole_like_count},"mass_properties":{"com_xyz_raw":mass_props["com_xyz_raw"],"com_offset_l":mass_props["com_offset_l"],"com_offset_m":mass_props["com_offset_m"],"com_offset_s":mass_props["com_offset_s"],"com_offset_norm":mass_props["com_offset_norm"],"inertia_principal_raw":mass_props["inertia_principal_raw"],"inertia_l_norm":mass_props["inertia_l_norm"],"inertia_m_norm":mass_props["inertia_m_norm"],"inertia_s_norm":mass_props["inertia_s_norm"]}}
    return feature_map, metadata

def build_feature_vector(feature_map):
    missing = [k for k in FEATURE_ORDER if k not in feature_map]
    if missing: raise KeyError(f"特征缺失: {missing}")
    return [float(feature_map[k]) for k in FEATURE_ORDER]

def get_weights(mode, overrides):
    base = STRICT_WEIGHTS.copy() if mode == "strict" else DEFAULT_WEIGHTS.copy()
    for k,v in overrides.items():
        if v is not None:
            base[k] = float(v)
    return base

def get_raw_aspects(rec):
    box = rec.metadata["bbox"]; l,m,s = max(box["l"],EPS), max(box["m"],EPS), max(box["s"],EPS)
    return l/m, m/s, l/s

def rerank_score(query_rec, cand_rec, base_cosine, mode, weights):
    qf, cf, qm, cm = query_rec.feature_map, cand_rec.feature_map, query_rec.metadata, cand_rec.metadata
    vector_score = weights["vector"] * base_cosine
    qbox, cbox = qm["bbox"], cm["bbox"]
    size_ratio = min(safe_div(min(qbox["l"], cbox["l"]), max(qbox["l"], cbox["l"]), 0.0), safe_div(min(qbox["m"], cbox["m"]), max(qbox["m"], cbox["m"]), 0.0), safe_div(min(qbox["s"], cbox["s"]), max(qbox["s"], cbox["s"]), 0.0))
    size_bonus = weights["size"] * size_ratio
    hole_gap = abs(qf["through_hole_like_count_norm"]-cf["through_hole_like_count_norm"]) + abs(qf["blind_hole_like_count_norm"]-cf["blind_hole_like_count_norm"])
    hole_bonus = max(0.0, weights["hole"] * (1.0 - 0.8*hole_gap))
    repeat_gap = abs(qf["repeated_cyl_radius_score"]-cf["repeated_cyl_radius_score"])
    repeat_bonus = max(0.0, weights["repeat"] * (1.0 - repeat_gap))
    face_type_gap = abs(qf["face_plane_ratio"]-cf["face_plane_ratio"]) + abs(qf["face_cylinder_ratio"]-cf["face_cylinder_ratio"]) + abs(qf["face_bspline_ratio"]-cf["face_bspline_ratio"])
    face_penalty = weights["face_penalty"] * face_type_gap
    complexity_gap = abs(qf["num_faces_norm"]-cf["num_faces_norm"]) + abs(qf["num_edges_norm"]-cf["num_edges_norm"])
    complexity_penalty = weights["complexity_penalty"] * complexity_gap
    qa1,qa2,qa3 = get_raw_aspects(query_rec); ca1,ca2,ca3 = get_raw_aspects(cand_rec)
    aspect_gap = abs(math.log(max(qa1, EPS))-math.log(max(ca1, EPS))) + abs(math.log(max(qa2, EPS))-math.log(max(ca2, EPS))) + abs(math.log(max(qa3, EPS))-math.log(max(ca3, EPS)))
    aspect_penalty = weights["aspect_penalty"] * min(aspect_gap/3.0, 1.5)
    com_gap = abs(qf["com_offset_l"]-cf["com_offset_l"]) + abs(qf["com_offset_m"]-cf["com_offset_m"]) + abs(qf["com_offset_s"]-cf["com_offset_s"]) + 0.5*abs(qf["com_offset_norm"]-cf["com_offset_norm"])
    com_penalty = weights["com_penalty"] * min(com_gap / 2.0, 1.5)

    inertia_gap = abs(qf["inertia_l_norm"]-cf["inertia_l_norm"]) + abs(qf["inertia_m_norm"]-cf["inertia_m_norm"]) + abs(qf["inertia_s_norm"]-cf["inertia_s_norm"])
    inertia_penalty = weights["inertia_penalty"] * min(inertia_gap / 1.5, 1.5)

    qtype, ctype = qm.get("shape_family","unknown"), cm.get("shape_family","unknown")
    if qtype == ctype: type_adjust = weights["type_bonus"]
    elif mode == "strict": type_adjust = -weights["type_penalty"]
    else: type_adjust = -0.5 * weights["type_penalty"]
    final_score = vector_score + size_bonus + hole_bonus + repeat_bonus + type_adjust - face_penalty - complexity_penalty - aspect_penalty - com_penalty - inertia_penalty
    return final_score, {"mode":mode,"base_cosine":round6(base_cosine),"vector_score":round6(vector_score),"size_bonus":round6(size_bonus),"hole_bonus":round6(hole_bonus),"repeat_bonus":round6(repeat_bonus),"type_adjust":round6(type_adjust),"face_penalty":round6(face_penalty),"complexity_penalty":round6(complexity_penalty),"aspect_penalty":round6(aspect_penalty),"com_penalty":round6(com_penalty),"inertia_penalty":round6(inertia_penalty),"aspect_gap":round6(aspect_gap),"com_gap":round6(com_gap),"inertia_gap":round6(inertia_gap),"size_ratio":round6(size_ratio),"final_score":round6(final_score)}

def explain_similarity(query_rec, cand_rec, score_details, mode):
    qf, cf, qm, cm = query_rec.feature_map, cand_rec.feature_map, query_rec.metadata, cand_rec.metadata
    reasons=[]; qbox, cbox = qm["bbox"], cm["bbox"]
    size_ratio = min(safe_div(min(qbox["l"], cbox["l"]), max(qbox["l"], cbox["l"]), 0.0), safe_div(min(qbox["m"], cbox["m"]), max(qbox["m"], cbox["m"]), 0.0), safe_div(min(qbox["s"], cbox["s"]), max(qbox["s"], cbox["s"]), 0.0))
    if size_ratio > 0.9: reasons.append("整体长宽厚比例接近")
    elif size_ratio > 0.75: reasons.append("整体尺寸轮廓较接近")
    if qm.get("shape_family")==cm.get("shape_family"): reasons.append(f"同属 {qm.get('shape_family')} 类型")
    if abs(qf["face_plane_ratio"]-cf["face_plane_ratio"]) < 0.08 and abs(qf["face_cylinder_ratio"]-cf["face_cylinder_ratio"]) < 0.08: reasons.append("平面/圆柱面构成相近")
    if abs(qf["through_hole_like_count_norm"]-cf["through_hole_like_count_norm"]) < 0.08: reasons.append("通孔类特征数量接近")
    if abs(qf["blind_hole_like_count_norm"]-cf["blind_hole_like_count_norm"]) < 0.08: reasons.append("盲孔类特征数量接近")
    if abs(qf["repeated_cyl_radius_score"]-cf["repeated_cyl_radius_score"]) < 0.08 and qf["repeated_cyl_radius_score"] > 0.2: reasons.append("存在相似的重复圆柱/孔阵列模式")
    if score_details.get("com_penalty", 0.0) < 0.03: reasons.append("质量中心相对偏移接近")
    if score_details.get("inertia_penalty", 0.0) < 0.03: reasons.append("主惯量分布接近")
    if mode == "strict" and score_details["aspect_penalty"] > 0.18: reasons.append("严格模式下比例差异被明显惩罚")
    if not reasons: reasons.append("全局几何统计特征接近")
    return reasons[:5]

def make_record(file_path):
    shape = load_shape(file_path); feature_map, metadata = extract_engineering_features(shape)
    return PartRecord(str(file_path), unit_vector(build_feature_vector(feature_map)), feature_map, metadata)

def build_index(root, index_path):
    files = list(iter_cad_files(root))
    if not files: raise FileNotFoundError(f"目录下未找到支持的 CAD 文件: {root}")
    logging.info("发现 %d 个 CAD 文件，开始建索引...", len(files))
    records=[]; failed=[]
    for i, file_path in enumerate(files, 1):
        logging.info("[%d/%d] 处理 %s", i, len(files), file_path)
        try: records.append(asdict(make_record(file_path)))
        except Exception as e:
            logging.exception("处理失败: %s", file_path); failed.append((str(file_path), str(e)))
    payload = {"version":3,"feature_order":FEATURE_ORDER,"root":str(root),"count":len(records),"records":records,"failed":[{"file":f,"error":err} for f,err in failed]}
    index_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    logging.info("索引已写入: %s", index_path); logging.info("成功: %d, 失败: %d", len(records), len(failed))

def load_index(index_path):
    payload = json.loads(index_path.read_text(encoding="utf-8"))
    if payload.get("feature_order") != FEATURE_ORDER: raise ValueError("索引 feature_order 与当前脚本不一致，请重建索引")
    return [PartRecord(item["file"], item["feature_vector"], item["feature_map"], item["metadata"]) for item in payload["records"]]

def build_faiss_index(records, backend):
    if faiss is None or np is None: raise RuntimeError("当前环境未安装 faiss 或 numpy")
    vecs = np.array([r.feature_vector for r in records], dtype="float32"); faiss.normalize_L2(vecs); dim = vecs.shape[1]
    if backend == "hnsw":
        index = faiss.IndexHNSWFlat(dim, 32, faiss.METRIC_INNER_PRODUCT); index.hnsw.efConstruction = 40; index.hnsw.efSearch = 64
    else:
        index = faiss.IndexFlatIP(dim)
    index.add(vecs); return index

def query_candidates_with_faiss(query_vec, records, topk, backend, candidate_multiplier=5):
    index = build_faiss_index(records, backend)
    q = np.array([query_vec], dtype="float32"); faiss.normalize_L2(q)
    k = min(len(records), max(topk*candidate_multiplier, topk))
    _, idx = index.search(q, k)
    return [int(i) for i in idx[0] if i >= 0]

def query_index(query_file, index_path, topk=10, mode="engineering", weights_override=None, use_faiss=False, faiss_backend="flat"):
    query_rec = make_record(query_file); db = load_index(index_path); weights = get_weights(mode, weights_override or {})
    candidate_indices = None; engine = "python"
    if use_faiss:
        try:
            candidate_indices = query_candidates_with_faiss(query_rec.feature_vector, db, topk, faiss_backend); engine = f"faiss:{faiss_backend}"
        except Exception as e:
            logging.warning("FAISS 不可用，自动回退到 Python 检索：%s", e)
    if candidate_indices is None: candidate_indices = list(range(len(db)))
    results=[]
    for idx in candidate_indices:
        rec = db[idx]; base = cosine_similarity(query_rec.feature_vector, rec.feature_vector)
        final_score, details = rerank_score(query_rec, rec, base, mode, weights); reasons = explain_similarity(query_rec, rec, details, mode)
        results.append({"file":rec.file,"score":round6(final_score),"base_cosine":round6(base),"engine":engine,"mode":mode,"shape_family":rec.metadata.get("shape_family"),"reasons":reasons,"score_details":details,"candidate_metadata":rec.metadata})
    results.sort(key=lambda x: x["score"], reverse=True)
    return results[:topk]

def cmd_index(args): build_index(Path(args.root), Path(args.index))

def cmd_query(args):
    overrides = {"vector":args.w_vector,"size":args.w_size,"hole":args.w_hole,"repeat":args.w_repeat,"face_penalty":args.w_face_penalty,"complexity_penalty":args.w_complexity_penalty,"aspect_penalty":args.w_aspect_penalty,"type_bonus":args.w_type_bonus,"type_penalty":args.w_type_penalty,"com_penalty":args.w_com_penalty,"inertia_penalty":args.w_inertia_penalty}
    results = query_index(Path(args.file), Path(args.index), args.topk, args.mode, overrides, args.use_faiss, args.faiss_backend)
    print(json.dumps({"query":args.file,"topk":args.topk,"mode":args.mode,"use_faiss":args.use_faiss,"faiss_backend":args.faiss_backend,"results":results}, ensure_ascii=False, indent=2))

def cmd_inspect(args): print(json.dumps(asdict(make_record(Path(args.file))), ensure_ascii=False, indent=2))

def build_parser():
    parser = argparse.ArgumentParser(description="CAD 相似度检索 MVP+（Python + FreeCAD，单文件增强版）")
    parser.add_argument("--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("index"); p.add_argument("--root", required=True); p.add_argument("--index", required=True); p.set_defaults(func=cmd_index)
    p = sub.add_parser("query"); p.add_argument("--file", required=True); p.add_argument("--index", required=True); p.add_argument("--topk", type=int, default=10); p.add_argument("--mode", choices=["engineering","strict"], default="engineering"); p.add_argument("--use-faiss", action="store_true"); p.add_argument("--faiss-backend", choices=["flat","hnsw"], default="flat")
    p.add_argument("--w-vector", type=float, default=None); p.add_argument("--w-size", type=float, default=None); p.add_argument("--w-hole", type=float, default=None); p.add_argument("--w-repeat", type=float, default=None); p.add_argument("--w-face-penalty", type=float, default=None); p.add_argument("--w-complexity-penalty", type=float, default=None); p.add_argument("--w-aspect-penalty", type=float, default=None); p.add_argument("--w-type-bonus", type=float, default=None); p.add_argument("--w-type-penalty", type=float, default=None); p.add_argument("--w-com-penalty", type=float, default=None); p.add_argument("--w-inertia-penalty", type=float, default=None); p.set_defaults(func=cmd_query)
    p = sub.add_parser("inspect"); p.add_argument("--file", required=True); p.set_defaults(func=cmd_inspect)
    return parser

def main(argv: Optional[Sequence[str]] = None):
    args = build_parser().parse_args(argv); setup_logging(args.verbose)
    try:
        args.func(args); return 0
    except Exception:
        logging.exception("执行失败"); return 1

if __name__ == "__main__":
    raise SystemExit(main())
