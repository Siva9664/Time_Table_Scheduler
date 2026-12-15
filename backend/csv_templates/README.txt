COMPLETE FILLED CSV DATASET
Based on official website templates (same headers).

HOW TO USE IN VS CODE / BACKEND
1. Copy all *_template.csv files into:
   Time_Table_Scheduler/backend/csv_templates/

2. Or copy the plain *.csv files into:
   Time_Table_Scheduler/backend/mock_data/

3. From backend/ (venv active):
   python scripts/seed_mock_data.py --clear
   OR
   python scripts/import_csv.py --type all

HOW TO UPLOAD IN FRONTEND
Upload in this order (each page has Upload CSV button):
1. Departments  -> departments_template.csv
2. Batches      -> batches_template.csv
3. Rooms        -> rooms_template.csv
4. Classes      -> classes_template.csv
5. Subjects     -> subjects_template.csv
6. Faculty      -> faculty_template.csv
7. Mapping      -> mappings_template.csv

COUNTS
- departments: 6
- batches: 2
- rooms: 18
- classes: 24
- subjects: 60
- faculty: 25
- mappings: 120
