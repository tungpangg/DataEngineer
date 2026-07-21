"""
ทดลองสร้าง Interactive HTML Map จากข้อมูลใน BigQuery

แปลง query จาก GEE Code Editor (ee.FeatureCollection.runBigQuery) มาเป็นสคริปต์ Python
ดึงข้อมูลจุด (POI) จาก BigQuery public dataset ของ OpenStreetMap
  bigquery-public-data.geo_openstreetmap.planet_features_points
กรองเฉพาะจุดที่อยู่ภายในขอบเขตประเทศไทย (tag ISO3166-1=TH, admin_level=2 จากตาราง
planet_features แบบ multipolygons) และมี tag amenity ตามที่ระบุ (default: hospital)
แล้ว render เป็น Interactive Map (folium) บันทึกเป็นไฟล์ HTML

ตัวอย่างการใช้งาน:
    python OSM-Points.py --project <YOUR_GCP_PROJECT_ID>
    python OSM-Points.py --project <YOUR_GCP_PROJECT_ID> --dry-run
    python OSM-Points.py --project <YOUR_GCP_PROJECT_ID> --amenity school --open
"""
from __future__ import annotations

import argparse
import sys
import webbrowser
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

TABLE_POINTS = "bigquery-public-data.geo_openstreetmap.planet_features_points"
TABLE_POLYGONS = "bigquery-public-data.geo_openstreetmap.planet_features"
APPROX_USD_PER_TIB = 6.25  # ราคาประมาณของ BigQuery on-demand query (US region)


def build_query(amenity: str, iso3166: str, admin_level: str, limit: int | None):
    """สร้าง SQL query เทียบเท่ากับ query ใน GEE Code Editor"""
    query = f"""
        WITH thailand AS (
            SELECT geometry
            FROM `{TABLE_POLYGONS}`
            WHERE feature_type = 'multipolygons'
              AND EXISTS (SELECT 1 FROM UNNEST(all_tags) t
                          WHERE t.key = 'ISO3166-1' AND t.value = @iso3166)
              AND EXISTS (SELECT 1 FROM UNNEST(all_tags) t
                          WHERE t.key = 'admin_level' AND t.value = @admin_level)
        )
        SELECT
            p.osm_id,
            (SELECT value FROM UNNEST(p.all_tags) WHERE key = 'name') AS name,
            (SELECT value FROM UNNEST(p.all_tags) WHERE key = 'amenity') AS amenity,
            ST_Y(p.geometry) AS lat,
            ST_X(p.geometry) AS lon
        FROM `{TABLE_POINTS}` p, thailand
        WHERE ST_WITHIN(p.geometry, thailand.geometry)
          AND EXISTS (SELECT 1 FROM UNNEST(p.all_tags) t
                      WHERE t.key = 'amenity' AND t.value = @amenity)
    """
    if limit:
        query += " LIMIT @limit"

    params = [
        ("iso3166", "STRING", iso3166),
        ("admin_level", "STRING", admin_level),
        ("amenity", "STRING", amenity),
    ]
    if limit:
        params.append(("limit", "INT64", limit))
    return query, params


def estimate_cost(client, query, params):
    """dry run query เพื่อดูจำนวน bytes ที่จะถูกประมวลผล ก่อนรันจริง"""
    from google.cloud import bigquery

    job_config = bigquery.QueryJobConfig(
        dry_run=True,
        query_parameters=[
            bigquery.ScalarQueryParameter(name, type_, value)
            for name, type_, value in params
        ],
    )
    job = client.query(query, job_config=job_config)
    gib = job.total_bytes_processed / (1024**3)
    tib = job.total_bytes_processed / (1024**4)
    print(
        f"Query จะประมวลผลข้อมูลประมาณ {gib:.3f} GiB "
        f"(≈ {tib * APPROX_USD_PER_TIB:.4f} USD)"
    )
    return job.total_bytes_processed


def load_csv(csv_path: Path):
    """โหลดข้อมูลจุดจากไฟล์ CSV ที่มีอยู่แล้ว (osm_id,name,amenity,lon,lat) โดยไม่ query BigQuery"""
    import pandas as pd

    return pd.read_csv(csv_path)


def render_map(df, output: Path, amenity: str):
    """สร้าง Interactive Map ด้วย folium แล้วบันทึกเป็นไฟล์ HTML"""
    import folium
    from folium.plugins import MarkerCluster

    if df.empty:
        raise SystemExit(
            "ไม่พบข้อมูลตาม filter ที่ระบุ — ลองปรับ --amenity/--iso/--admin-level"
        )

    fmap = folium.Map(location=[13.75, 100.5], zoom_start=6, tiles="OpenStreetMap")
    cluster = MarkerCluster(name=f"{amenity} TH").add_to(fmap)

    for _, row in df.iterrows():
        label = row.get("name") or "(ไม่มีชื่อ)"
        popup = f"{label}<br>amenity: {row.get('amenity')}"
        folium.CircleMarker(
            location=[row["lat"], row["lon"]],
            radius=4,
            color="#FF0000",
            fill=True,
            fill_color="#FF0000",
            fill_opacity=1.0,
            popup=popup,
            tooltip=label,
        ).add_to(cluster)

    folium.LayerControl().add_to(fmap)
    fmap.save(str(output))
    print(f"บันทึกแผนที่ ({len(df)} จุด) ไว้ที่: {output.resolve()}")


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--project", default=None, help="GCP project ID สำหรับใช้เป็น billing project (ไม่ต้องระบุถ้าใช้ --csv)")
    parser.add_argument("--csv", default=None, help="path ไฟล์ CSV ข้อมูลจุดที่มีอยู่แล้ว (osm_id,name,amenity,lon,lat) ใช้แทนการ query BigQuery")
    parser.add_argument("--amenity", default="hospital", help="ค่า tag amenity ที่ต้องการกรอง (default: hospital)")
    parser.add_argument("--iso", default="TH", help="ค่า tag ISO3166-1 ของประเทศ (default: TH)")
    parser.add_argument("--admin-level", default="2", help="ค่า tag admin_level ของขอบเขตประเทศ (default: 2)")
    parser.add_argument("--limit", type=int, default=None, help="จำนวนแถวสูงสุดที่จะดึง (default: ไม่จำกัด)")
    parser.add_argument("--output", default="OSM-Points.html", help="path ไฟล์ HTML ผลลัพธ์")
    parser.add_argument("--dry-run", action="store_true", help="ประมาณการ cost โดยไม่ query ข้อมูลจริง")
    parser.add_argument("--yes", action="store_true", help="ข้ามการยืนยันเมื่อ query มีขนาดใหญ่")
    parser.add_argument("--cost-threshold-gib", type=float, default=1.0, help="ขนาดข้อมูล (GiB) ที่จะขอ confirm ก่อน query จริง (default: 1.0)")
    parser.add_argument("--open", action="store_true", help="เปิดไฟล์ HTML ผลลัพธ์ในเบราว์เซอร์อัตโนมัติ")
    args = parser.parse_args()

    csv_path = args.csv
    if not csv_path and not args.project:
        default_csv = Path(__file__).with_name("OSM-Points.csv")
        if default_csv.exists():
            csv_path = str(default_csv)
            print(f"ไม่ได้ระบุ --csv/--project — ใช้ไฟล์ที่พบอยู่แล้ว: {default_csv}")

    if csv_path:
        df = load_csv(Path(csv_path))
        print(f"โหลดข้อมูลจาก CSV ได้ {len(df)} แถว")
    else:
        if not args.project:
            parser.error("ต้องระบุ --project (สำหรับ query BigQuery) หรือ --csv (สำหรับใช้ไฟล์ที่มีอยู่แล้ว)")

        try:
            from google.cloud import bigquery
        except ImportError:
            sys.exit(
                "ไม่พบ google-cloud-bigquery — ติดตั้งก่อนด้วย: "
                "pip install google-cloud-bigquery db-dtypes pyarrow"
            )

        client = bigquery.Client(project=args.project)
        query, params = build_query(args.amenity, args.iso, args.admin_level, args.limit)

        total_bytes = estimate_cost(client, query, params)
        if args.dry_run:
            print("--dry-run: ไม่ได้ query ข้อมูลจริง")
            return

        threshold_bytes = args.cost_threshold_gib * (1024**3)
        if total_bytes > threshold_bytes and not args.yes:
            answer = input(
                f"Query นี้จะประมวลผลข้อมูลเกิน {args.cost_threshold_gib} GiB "
                "ต้องการดำเนินการต่อหรือไม่? [y/N]: "
            )
            if answer.strip().lower() != "y":
                sys.exit("ยกเลิกการทำงาน")

        print("กำลัง query ข้อมูลจาก BigQuery ...")
        job_config = bigquery.QueryJobConfig(
            query_parameters=[
                bigquery.ScalarQueryParameter(name, type_, value)
                for name, type_, value in params
            ]
        )
        df = client.query(query, job_config=job_config).to_dataframe()
        print(f"ได้ผลลัพธ์ {len(df)} แถว")

    output = Path(args.output)
    render_map(df, output, args.amenity)

    if args.open:
        webbrowser.open(output.resolve().as_uri())


if __name__ == "__main__":
    main()
