"""
Simple PDF Table Detection and Merging
- Detect tables using Camelot
- Auto-merge if no text between tables  
- Export each logical table to separate Excel file
"""

import camelot
import pandas as pd
import pdfplumber
import os
from typing import List, Dict, Tuple

class PDFTableMerger:
    def __init__(self, pdf_path: str, output_dir: str = "UC_table"):
        """
        Initialize with PDF path and output directory
        """
        # Normalize path to avoid issues with backslashes
        self.pdf_path = os.path.normpath(pdf_path)
        self.output_dir = output_dir
        
        # Check if PDF exists
        if not os.path.exists(self.pdf_path):
            raise FileNotFoundError(f"PDF file not found: {self.pdf_path}")
        
        # Create output directory if not exists
        if not os.path.exists(output_dir):
            os.makedirs(output_dir)
    
    def detect_tables_with_positions(self) -> List[Dict]:
        """
        Detect all tables using Camelot and get their positions
        """
        print(f"🔍 Detecting tables in {self.pdf_path}...")
        
        # Use Camelot to detect tables
        tables = camelot.read_pdf(self.pdf_path, pages='all', flavor='lattice')
        
        # If no tables found with lattice, try stream
        if len(tables) == 0:
            print("   No tables found with lattice method, trying stream...")
            tables = camelot.read_pdf(self.pdf_path, pages='all', flavor='stream')
        
        table_info = []
        for i, table in enumerate(tables):
            # Camelot bbox: (x0, y0, x1, y1) where y0 is bottom, y1 is top
            camelot_bbox = table._bbox
            
            info = {
                'index': i,
                'page': table.page,
                'data': table.df,  # Pandas DataFrame
                'camelot_bbox': camelot_bbox,  # Original Camelot bbox
                'x0': float(camelot_bbox[0]),      # Left edge
                'y0': float(camelot_bbox[1]),      # Bottom edge (Camelot coords)
                'x1': float(camelot_bbox[2]),      # Right edge
                'y1': float(camelot_bbox[3]),      # Top edge (Camelot coords)
                'top': float(camelot_bbox[3]),     # Top of table
                'bottom': float(camelot_bbox[1]),  # Bottom of table
            }
            table_info.append(info)
            print(f"   Table {i+1}: Page {table.page}, Shape {table.df.shape}")
        
        return table_info
    
    def check_text_between_tables(self, table1: Dict, table2: Dict) -> bool:
        """
        Check if there's text between two tables using pdfplumber
        Returns True if text exists (tables should be separate)
        """
        with pdfplumber.open(self.pdf_path) as pdf:
            # Case 1: Tables on same page
            if table1['page'] == table2['page']:
                page = pdf.pages[table1['page'] - 1]  # pdfplumber uses 0-index
                
                # Get page height to convert coordinates
                page_height = page.height
                
                # Convert Camelot coordinates to pdfplumber coordinates
                # Camelot: origin at bottom-left, y increases upward
                # pdfplumber: origin at top-left, y increases downward
                
                # Area between tables in pdfplumber coordinates
                gap_top = page_height - table1['top']      # Top of gap (bottom of table1)
                gap_bottom = page_height - table2['bottom'] # Bottom of gap (top of table2)
                
                # Make sure coordinates are in correct order
                if gap_bottom < gap_top:
                    gap_top, gap_bottom = gap_bottom, gap_top
                
                # Skip if no gap or negative gap
                if gap_bottom - gap_top <= 0:
                    print(f"    Tables overlap or touch - considering as continuous")
                    return False
                
                between_bbox = (
                    table1['x0'],     # x0 - left
                    gap_top,          # top of gap
                    table1['x1'],     # x1 - right  
                    gap_bottom        # bottom of gap
                )
                
                try:
                    # Extract text in between area
                    text = page.within_bbox(between_bbox).extract_text()
                    
                    if text and text.strip():
                        # Clean text for display
                        clean_text = ' '.join(text.strip().split())[:100]
                        print(f"   📝 Found text between tables: '{clean_text}...'")
                        return True
                except Exception as e:
                    print(f"    Error checking text between tables: {e}")
                    # If error, assume tables are separate to be safe
                    return True
                    
            # Case 2: Tables on consecutive pages
            elif table2['page'] - table1['page'] == 1:
                # Check if table1 is at bottom of page and table2 at top
                print(f"   📄 Tables on consecutive pages {table1['page']} → {table2['page']}")
                
                # Check for text at top of page 2
                page2 = pdf.pages[table2['page'] - 1]
                page_height = page2.height
                
                # Convert table2 coordinates to pdfplumber
                table2_top_pdfplumber = page_height - table2['top']
                
                # Check area above table2 (first 50 points or until table)
                check_height = min(50, table2_top_pdfplumber)
                if check_height > 5:
                    check_bbox = (
                        0,  # Full width of page
                        0,  # Top of page
                        page2.width,  # Full width
                        check_height  # Until just above table
                    )
                    
                    try:
                        text = page2.within_bbox(check_bbox).extract_text()
                        if text and text.strip():
                            clean_text = ' '.join(text.strip().split())[:100]
                            print(f"   📝 Found text above table on page {table2['page']}: '{clean_text}...'")
                            return True
                        else:
                            print(f"    No text found above table on page {table2['page']} - likely continuous")
                    except Exception as e:
                        print(f"    Could not check for text on page {table2['page']}: {e}")
                
                return False
                
            # Case 3: Tables on non-consecutive pages
            else:
                print(f"   📄 Tables on non-consecutive pages - keeping separate")
                return True  # Definitely separate
        
        return False
    
    def group_tables(self, tables: List[Dict]) -> List[List[Dict]]:
        """
        Group tables that should be merged
        """
        if not tables:
            return []
        
        print("\n🔗 Analyzing table relationships...")
        
        groups = []
        current_group = [tables[0]]
        
        for i in range(1, len(tables)):
            prev_table = tables[i-1]
            curr_table = tables[i]
            
            print(f"\nChecking Table {prev_table['index']+1} → Table {curr_table['index']+1}:")
            
            # Check if there's text between them
            has_text = self.check_text_between_tables(prev_table, curr_table)
            
            if has_text:
                # Text found - start new group
                print(f"    Separator found - keeping tables separate")
                groups.append(current_group)
                current_group = [curr_table]
            else:
                # No text - merge with current group
                print(f"    No separator - merging tables")
                current_group.append(curr_table)
        
        # Add last group
        groups.append(current_group)
        
        return groups
    
    def merge_table_group(self, table_group: List[Dict]) -> pd.DataFrame:
        """
        Merge multiple tables into one DataFrame
        """
        if len(table_group) == 1:
            return table_group[0]['data']
        
        # Concatenate all DataFrames
        dfs = [table['data'] for table in table_group]
        merged = pd.concat(dfs, ignore_index=True)
        
        return merged
    
    def export_to_excel(self, groups: List[List[Dict]]):
        """
        Export each table group to separate Excel file
        """
        print("\n Exporting to Excel files...")
        
        for group_idx, group in enumerate(groups):
            # Merge tables in group
            merged_df = self.merge_table_group(group)
            
            # Generate filename
            if len(group) == 1:
                # Single table
                table = group[0]
                filename = f"table_{group_idx+1}_page{table['page']}.xlsx"
                desc = f"Table {group_idx+1} (Page {table['page']})"
            else:
                # Merged tables
                pages = [t['page'] for t in group]
                page_range = f"{min(pages)}-{max(pages)}"
                filename = f"table_{group_idx+1}_merged_pages{page_range}.xlsx"
                desc = f"Table {group_idx+1} (Merged from {len(group)} tables, Pages {page_range})"
            
            filepath = os.path.join(self.output_dir, filename)
            
            # Export to Excel
            merged_df.to_excel(filepath, index=False, engine='openpyxl')
            
            print(f"    {desc}")
            print(f"      Shape: {merged_df.shape}")
            print(f"      Saved: {filepath}")
    
    def process(self):
        """
        Main processing pipeline
        """
        print("="*60)
        print("PDF TABLE EXTRACTION AND MERGING")
        print("="*60)
        
        # Step 1: Detect tables
        tables = self.detect_tables_with_positions()
        
        if not tables:
            print(" No tables found in PDF")
            return
        
        print(f"\n Found {len(tables)} tables total")
        
        # Step 2: Group tables (merge if no text between)
        groups = self.group_tables(tables)
        
        print(f"\n Grouped into {len(groups)} logical tables")
        for i, group in enumerate(groups):
            if len(group) == 1:
                print(f"   Group {i+1}: Single table from page {group[0]['page']}")
            else:
                pages = [t['page'] for t in group]
                print(f"   Group {i+1}: Merged {len(group)} tables from pages {pages}")
        
        # Step 3: Export to Excel
        self.export_to_excel(groups)
        
        print("\n✨ Processing complete!")
        print(f"📂 Output directory: {self.output_dir}")
        
        return groups


# ============================================================================
# USAGE EXAMPLE
# ============================================================================

def main():
    # Example usage - use raw string for Windows paths
    pdf_path = r"document.pdf"  # Use r"..." for paths with backslashes
    output_dir = "extracted_tables"
    
    # Create merger instance
    merger = PDFTableMerger(pdf_path, output_dir)
    
    # Process PDF
    result = merger.process()
    
    # Optional: Get summary
    print("\n" + "="*60)
    print("SUMMARY")
    print("="*60)
    if result:
        total_original = sum(len(group) for group in result)
        print(f"Original tables detected: {total_original}")
        print(f"Final tables after merging: {len(result)}")
        print(f"Tables merged: {total_original - len(result)}")


# ============================================================================
# SIMPLE USAGE (Minimal code)
# ============================================================================

def simple_process(pdf_path: str):
    """
    Simplest possible usage - one function call
    """
    merger = PDFTableMerger(pdf_path)
    merger.process()


# ============================================================================
# REQUIREMENTS
# ============================================================================

"""
Installation:
pip install camelot-py[cv]
pip install pdfplumber
pip install pandas
pip install openpyxl

Note: Camelot might need additional dependencies:
- For Ubuntu/Debian: apt-get install python3-tk ghostscript
- For Mac: brew install tk ghostscript
"""

if __name__ == "__main__":
    # Run with your PDF - Examples for different OS

    # Windows - use one of these formats:
    # pdf_path = r"E:\PyMuPDF\input\ungluuquang_test.pdf"  # Raw string
    # pdf_path = "E:\\PyMuPDF\\input\\ungluuquang_test.pdf"  # Escaped
    # pdf_path = "E:/PyMuPDF/input/ungluuquang_test.pdf"  # Forward slash

    # Mac/Linux:
    # pdf_path = "/home/user/documents/test.pdf"

    # Relative path (works everywhere):
    # pdf_path = "your_document.pdf"

    # For your case, use:
    # pdf_path = r"D:\extractv3\selected_pdf\thangkieuduc.pdf"
    # pdf_path = r"D:\extractv3\selected_pdf\thangkieuduc.pdf"

    # pdf_path = r"D:\extractv3\benchmark\selected_pdf\001-3.5 - MôtảcácUsecase.pdf"
    pdf_path = r"D:\extractv3\benchmark\selected_pdf\4-022-3.4 - Đặc tả các usecase.pdf"
    # pdf_path = r"D:\extractv3\benchmark\selected_pdf\013-3.3 - . Ca sử dụng.pdf"
    # pdf_path = r"D:\extractv3\benchmark\selected_pdf\2-022-3.3.2 - Môtảcasửdụng.pdf"
    simple_process(pdf_path)
