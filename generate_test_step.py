#!/usr/bin/env python3
"""Generate sample STEP files in a FreeCAD runtime."""

import math
import os
import sys


def main():
    # 检查 FreeCAD 环境
    try:
        import FreeCAD as App
        import Part
    except Exception as e:
        print(f"[ERROR] 无法导入 FreeCAD/Part: {e}", file=sys.stderr)
        print("[ERROR] 请用 FreeCADCmd 运行此脚本", file=sys.stderr)
        return 1

    # 兼容 FreeCADCmd -c exec(open(...)) 模式（此时 __file__ 不存在）
    try:
        script_dir = os.path.dirname(os.path.abspath(__file__))
    except NameError:
        script_dir = os.path.abspath(os.path.dirname(sys.argv[0]) or ".")
    out_dir = os.path.join(script_dir, "test_parts")
    os.makedirs(out_dir, exist_ok=True)

    def save_step(shape, name):
        path = os.path.join(out_dir, f"{name}.step")
        try:
            shape.exportStep(path)
            print(f"  OK: {name}.step")
            sys.stdout.flush()
        except Exception as e:
            print(f"  FAIL: {name}.step - {e}", file=sys.stderr)
            sys.stderr.flush()

    print("开始生成测试 STEP 文件...")
    print(f"输出目录: {out_dir}")
    sys.stdout.flush()

    # --- 1. 简单立方体 (100x60x40) ---
    print("[1/12] 立方体...")
    sys.stdout.flush()
    try:
        box = Part.makeBox(100, 60, 40)
        save_step(box, "01_box_100x60x40")
    except Exception as e:
        print(f"  ERROR: {e}", file=sys.stderr)

    # --- 2. 圆柱体 (r=30, h=80) ---
    print("[2/12] 圆柱体...")
    sys.stdout.flush()
    try:
        cyl = Part.makeCylinder(30, 80)
        save_step(cyl, "02_cylinder_r30_h80")
    except Exception as e:
        print(f"  ERROR: {e}", file=sys.stderr)

    # --- 3. 带通孔的板 ---
    print("[3/12] 带通孔的板...")
    sys.stdout.flush()
    try:
        plate = Part.makeBox(200, 100, 20)
        hole = Part.makeCylinder(8, 20)
        plate = plate.cut(hole)
        save_step(plate, "03_plate_through_hole")
    except Exception as e:
        print(f"  ERROR: {e}", file=sys.stderr)

    # --- 4. 带盲孔的块 ---
    print("[4/12] 带盲孔的块...")
    sys.stdout.flush()
    try:
        block = Part.makeBox(100, 100, 50)
        h1 = Part.makeCylinder(6, 30)
        h1.translate(App.Vector(30, 50, 0))
        block = block.cut(h1)
        h2 = Part.makeCylinder(6, 20)
        h2.translate(App.Vector(70, 50, 0))
        block = block.cut(h2)
        save_step(block, "04_block_blind_holes")
    except Exception as e:
        print(f"  ERROR: {e}", file=sys.stderr)

    # --- 5. 球体 ---
    print("[5/12] 球体...")
    sys.stdout.flush()
    try:
        sph = Part.makeSphere(25)
        save_step(sph, "05_sphere_r25")
    except Exception as e:
        print(f"  ERROR: {e}", file=sys.stderr)

    # --- 6. 4孔法兰盘 ---
    print("[6/12] 4孔法兰盘...")
    sys.stdout.flush()
    try:
        body = Part.makeCylinder(60, 15)
        center_hole = Part.makeCylinder(20, 15)
        body = body.cut(center_hole)
        for i in range(4):
            angle = i * math.pi / 2.0
            x = 45 * math.cos(angle)
            y = 45 * math.sin(angle)
            h = Part.makeCylinder(6, 15)
            h.translate(App.Vector(x, y, 0))
            body = body.cut(h)
        save_step(body, "06_flange_4holes")
    except Exception as e:
        print(f"  ERROR: {e}", file=sys.stderr)

    # --- 7. 长薄板 ---
    print("[7/12] 长薄板...")
    sys.stdout.flush()
    try:
        plate = Part.makeBox(500, 50, 3)
        save_step(plate, "07_thin_plate_500x50x3")
    except Exception as e:
        print(f"  ERROR: {e}", file=sys.stderr)

    # --- 8. L形支架 ---
    print("[8/12] L形支架...")
    sys.stdout.flush()
    try:
        arm1 = Part.makeBox(80, 40, 20)
        arm2 = Part.makeBox(40, 80, 20)
        arm2.translate(App.Vector(0, -40, 0))
        l_shape = arm1.fuse(arm2)
        save_step(l_shape, "08_L_bracket")
    except Exception as e:
        print(f"  ERROR: {e}", file=sys.stderr)

    # --- 9. 锥面体 ---
    print("[9/12] 锥面体...")
    sys.stdout.flush()
    try:
        cone = Part.makeCone(40, 20, 60)
        save_step(cone, "09_cone_r40_r20_h60")
    except Exception as e:
        print(f"  ERROR: {e}", file=sys.stderr)

    # --- 10. 倒圆角块 ---
    print("[10/12] 倒圆角块...")
    sys.stdout.flush()
    try:
        box = Part.makeBox(100, 80, 60)
        try:
            filleted = box.makeFillet(10, box.Edges)
            save_step(filleted, "10_filleted_block")
        except Exception as fe:
            print(f"  倒角失败({fe})，保存原始立方体", file=sys.stderr)
            save_step(box, "10_filleted_block")
    except Exception as e:
        print(f"  ERROR: {e}", file=sys.stderr)

    # --- 11. 环形体 ---
    print("[11/12] 环形体...")
    sys.stdout.flush()
    try:
        torus = Part.makeTorus(40, 10)
        save_step(torus, "11_torus_R40_r10")
    except Exception as e:
        print(f"  ERROR: {e}", file=sys.stderr)

    # --- 12. 6孔法兰盘 ---
    print("[12/12] 6孔法兰盘...")
    sys.stdout.flush()
    try:
        body = Part.makeCylinder(75, 20)
        center_hole = Part.makeCylinder(25, 20)
        body = body.cut(center_hole)
        for i in range(6):
            angle = i * math.pi / 3.0
            x = 55 * math.cos(angle)
            y = 55 * math.sin(angle)
            h = Part.makeCylinder(8, 20)
            h.translate(App.Vector(x, y, 0))
            body = body.cut(h)
        save_step(body, "12_flange_6holes")
    except Exception as e:
        print(f"  ERROR: {e}", file=sys.stderr)

    print("\n全部生成完毕！")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    rc = main()
    sys.exit(rc)
