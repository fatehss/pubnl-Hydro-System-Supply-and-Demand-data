import crypto from "node:crypto";
import fs from "node:fs/promises";
import path from "node:path";

import {
  FileBlob,
  SpreadsheetFile,
  Workbook,
} from "@oai/artifact-tool";


const HEADER_FILL = "#17365D";
const HEADER_FONT = "#FFFFFF";
const FORMULA_ERROR = /^#(?:REF!|DIV\/0!|VALUE!|NAME\?|N\/A)$/;
const CHUNK_ROWS = 4000;
const DENSE_LAYOUT_CELL_THRESHOLD = 1_000_000;
const STRONG_BOUNDARY_FIELDS = new Set(["peak_error_mw", "rated_mw", "value"]);


async function writeJson(destination, value) {
  await fs.writeFile(destination, `${JSON.stringify(value, null, 2)}\n`, "utf8");
}


async function cleanupTemporaryArtifacts(temporaryPath) {
  const directory = path.dirname(temporaryPath);
  const temporaryBasename = path.basename(temporaryPath);
  let entries;
  try {
    entries = await fs.readdir(directory, { withFileTypes: true });
  } catch (error) {
    if (error?.code === "ENOENT") return;
    throw error;
  }
  await Promise.all(
    entries
      .filter(
        (entry) =>
          entry.isFile() &&
          (entry.name === temporaryBasename ||
            entry.name.startsWith(`${temporaryBasename}.`)),
      )
      .map((entry) => fs.rm(path.join(directory, entry.name), { force: true })),
  );
}


function columnName(index) {
  let value = index + 1;
  let result = "";
  while (value > 0) {
    value -= 1;
    result = String.fromCharCode(65 + (value % 26)) + result;
    value = Math.floor(value / 26);
  }
  return result;
}


function safeName(value) {
  return value.replace(/[^A-Za-z0-9_-]+/g, "_");
}


function isFormula(value) {
  return value !== null && typeof value === "object" && typeof value.formula === "string";
}


function excelValue(value, type) {
  if (value === null || value === undefined || isFormula(value)) {
    return null;
  }
  if (type === "date") {
    if (typeof value !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(value)) {
      throw new Error(`invalid ISO date value: ${String(value)}`);
    }
    return new Date(`${value}T00:00:00.000Z`);
  }
  if (type === "number" || type === "confidence") {
    if (typeof value !== "number" || !Number.isFinite(value)) {
      throw new Error(`invalid numeric value: ${String(value)}`);
    }
  }
  if (type === "integer") {
    if (!Number.isInteger(value)) {
      throw new Error(`invalid integer value: ${String(value)}`);
    }
  }
  if (type === "boolean" && typeof value !== "boolean") {
    throw new Error(`invalid boolean value: ${String(value)}`);
  }
  return value;
}


function displayLength(value) {
  if (value === null || value === undefined) return 0;
  if (isFormula(value)) return value.formula.length;
  return String(value).length;
}


function numberFormatFor(type) {
  if (type === "date") return "yyyy-mm-dd";
  if (type === "number") return "#,##0.0";
  if (type === "integer" || type === "formula") return "#,##0";
  if (type === "confidence") return "0.00";
  return null;
}


function widthFor(column, rows) {
  const sample = rows.slice(0, 200);
  let width = Math.max(10, column.name.length + 2);
  for (const row of sample) {
    width = Math.max(width, displayLength(row[column.name]) + 2);
  }
  if (column.name === "document_sha256") return 42;
  if (column.type === "date") return 12;
  if (column.type === "boolean") return Math.max(14, Math.min(width, 18));
  if (column.type === "formula") return 14;
  return Math.min(width, 60);
}


function writeSheet(workbook, workbookIndex, sheetIndex, specification) {
  const sheet = workbook.worksheets.add(specification.name);
  const columns = specification.columns;
  const rows = specification.rows;
  const headers = columns.map((column) => column.name);
  const columnCount = columns.length;
  const rowCount = rows.length;
  const denseLayout = specification.dense_layout === true;
  const lastColumn = columnName(columnCount - 1);

  sheet.getRangeByIndexes(0, 0, 1, columnCount).values = [headers];
  for (let start = 0; start < rowCount; start += CHUNK_ROWS) {
    const chunk = rows.slice(start, start + CHUNK_ROWS);
    const values = chunk.map((row) =>
      columns.map((column) => excelValue(row[column.name], column.type)),
    );
    sheet.getRangeByIndexes(start + 1, 0, chunk.length, columnCount).values = values;
    for (let columnIndex = 0; columnIndex < columnCount; columnIndex += 1) {
      if (columns[columnIndex].type !== "formula") continue;
      const formulas = chunk.map((row) => {
        const value = row[columns[columnIndex].name];
        if (!isFormula(value)) {
          throw new Error(`missing formula in ${specification.name}.${columns[columnIndex].name}`);
        }
        return [value.formula];
      });
      sheet.getRangeByIndexes(start + 1, columnIndex, chunk.length, 1).formulas = formulas;
    }
  }

  const header = sheet.getRange(`A1:${lastColumn}1`);
  header.format = {
    fill: HEADER_FILL,
    font: { bold: true, color: HEADER_FONT },
    borders: { preset: "outside", style: "thin", color: "#A6B6C8" },
    verticalAlignment: "center",
    wrapText: true,
  };
  header.format.rowHeight = 30;
  sheet.freezePanes.freezeRows(1);
  sheet.showGridLines = false;

  if (rowCount > 0) {
    for (let columnIndex = 0; columnIndex < columnCount; columnIndex += 1) {
      const column = columns[columnIndex];
      const dataRange = sheet.getRangeByIndexes(1, columnIndex, rowCount, 1);
      const numberFormat = numberFormatFor(column.type);
      if (numberFormat !== null) dataRange.format.numberFormat = numberFormat;
      if (
        [
          "document_sha256",
          "raw_text",
          "description",
          "issues",
          "extraction_warnings",
          "chart_warnings",
          "source_url",
        ].includes(
          column.name,
        )
      ) {
        dataRange.format.wrapText = true;
      }
    }
  }

  const usedRows = Math.max(1, rowCount + 1);
  for (let columnIndex = 0; columnIndex < columnCount; columnIndex += 1) {
    sheet.getRangeByIndexes(0, columnIndex, usedRows, 1).format.columnWidth = widthFor(
      columns[columnIndex],
      rows,
    );
  }
  if (
    columns.some((column) =>
      [
        "document_sha256",
        "raw_text",
        "description",
        "issues",
        "extraction_warnings",
        "chart_warnings",
      ].includes(column.name),
    ) &&
    rowCount > 0 &&
    !denseLayout
  ) {
    sheet.getRangeByIndexes(1, 0, rowCount, columnCount).format.rowHeight = 36;
  }
  if (rowCount > 0 && !denseLayout) {
    sheet.getRangeByIndexes(1, 0, rowCount, columnCount).format.borders = {
      insideVertical: { style: "thin", color: "#B8C9D9" },
    };
    for (let columnIndex = 0; columnIndex < columnCount; columnIndex += 1) {
      if (!STRONG_BOUNDARY_FIELDS.has(columns[columnIndex].name)) continue;
      sheet.getRangeByIndexes(1, columnIndex, rowCount, 1).format.borders = {
        right: { style: "medium", color: "#71869B" },
      };
    }
  }

  const tableRange = `A1:${lastColumn}${Math.max(1, rowCount + 1)}`;
  const tableName = `T${workbookIndex + 1}_${sheetIndex + 1}_${safeName(specification.name)}`;
  const table = sheet.tables.add(tableRange, true, tableName);
  table.style = "TableStyleMedium2";
  table.showFilterButton = true;
  table.showBandedColumns = false;
  return { sheet, rowCount, columnCount };
}


function formulaErrorCount(matrix) {
  let count = 0;
  for (const row of matrix ?? []) {
    for (const value of row ?? []) {
      if (typeof value === "string" && FORMULA_ERROR.test(value.trim())) count += 1;
    }
  }
  return count;
}


function normalizedCell(value, header) {
  if (value instanceof Date) {
    return header.endsWith("_date") ? value.toISOString().slice(0, 10) : value.toISOString();
  }
  if (header.endsWith("_date") && typeof value === "number") {
    const milliseconds = Math.round((value - 25569) * 86400000);
    return new Date(milliseconds).toISOString().slice(0, 10);
  }
  return value ?? null;
}


async function inspectWorkbook(workbook, expectedSheetNames = null, specifications = null) {
  const sheetNames = workbook.worksheets.items.map((sheet) => sheet.name);
  if (expectedSheetNames !== null && JSON.stringify(sheetNames) !== JSON.stringify(expectedSheetNames)) {
    throw new Error(`sheet-name verification failed: ${JSON.stringify(sheetNames)}`);
  }

  const normalizedSheets = [];
  const sheetMetadata = {};
  const sampleRows = {};
  let errors = 0;
  const specificationsByName = new Map(
    (specifications ?? []).map((specification) => [specification.name, specification]),
  );
  for (const sheet of workbook.worksheets.items) {
    const usedRange = sheet.getUsedRange();
    const values = usedRange?.values ?? [];
    const formulas = usedRange?.formulas ?? [];
    const displayFormulas = usedRange?.displayFormulas ?? [];
    errors += formulaErrorCount(values) + formulaErrorCount(displayFormulas);
    const headers = (values[0] ?? []).map((value) => String(value ?? ""));
    const specification = specificationsByName.get(sheet.name);
    const denseLayout =
      specification?.dense_layout === true ||
      (specification === undefined &&
        Math.max(0, values.length - 1) * headers.length > DENSE_LAYOUT_CELL_THRESHOLD);
    const normalizedValues = values.map((row) =>
      row.map((value, index) => normalizedCell(value, headers[index] ?? "")),
    );
    const formulaCells = [];
    for (let rowIndex = 0; rowIndex < formulas.length; rowIndex += 1) {
      for (let columnIndex = 0; columnIndex < (formulas[rowIndex] ?? []).length; columnIndex += 1) {
        const formula = formulas[rowIndex][columnIndex];
        if (typeof formula !== "string" || !formula.startsWith("=")) continue;
        formulaCells.push({
          cell: `${columnName(columnIndex)}${rowIndex + 1}`,
          row_key: normalizedValues[rowIndex]?.[0] ?? null,
          column: headers[columnIndex] ?? null,
          formula,
          calculated_value: normalizedValues[rowIndex]?.[columnIndex] ?? null,
        });
      }
    }
    normalizedSheets.push({ name: sheet.name, values: normalizedValues, formulas });

    const sample = {};
    const sampleValues = values[1] ?? [];
    const sampleFormulas = formulas[1] ?? [];
    for (let index = 0; index < headers.length; index += 1) {
      const formula = sampleFormulas[index];
      sample[headers[index]] =
        typeof formula === "string" && formula.startsWith("=")
          ? formula
          : normalizedCell(sampleValues[index], headers[index]);
    }
    sampleRows[sheet.name] = sample;
    sheetMetadata[sheet.name] = {
      row_count: Math.max(0, values.length - 1),
      column_count: headers.length,
      freeze_row_1: true,
      show_grid_lines: sheet.showGridLines === true,
      has_filter_table: sheet.tables.items.length > 0,
      header_fill: HEADER_FILL,
      header_font_color: HEADER_FONT,
      has_inside_vertical_borders: values.length > 1 && !denseLayout,
      document_sha256_width: headers.includes("document_sha256") ? 42 : null,
      data_row_height: values.length > 1 && !denseLayout ? 36 : null,
      formula_cells: formulaCells,
      strong_boundary_after: headers.filter((header) => STRONG_BOUNDARY_FIELDS.has(header)),
    };

    // Required final formula-error scan through the artifact-tool inspection API.
    await workbook.inspect({
      kind: "match",
      sheetId: sheet.name,
      searchTerm: "#REF!|#DIV/0!|#VALUE!|#NAME\\?|#N/A",
      options: { useRegex: true, maxResults: 300 },
      maxChars: 2000,
      summary: `formula error scan for ${sheet.name}`,
    });
  }
  const logicalSha256 = crypto
    .createHash("sha256")
    .update(JSON.stringify(normalizedSheets))
    .digest("hex");
  return {
    sheet_names: sheetNames,
    sheets: sheetMetadata,
    sample_rows: sampleRows,
    formula_error_count: errors,
    all_sheets_reopenable: true,
    logical_sha256: logicalSha256,
  };
}


function expectedSampleRow(specification) {
  const source = specification.rows[0] ?? {};
  const result = {};
  for (const column of specification.columns) {
    const value = source[column.name];
    result[column.name] = isFormula(value)
      ? value.formula
      : value === "" || value === undefined
        ? null
        : value;
  }
  return result;
}


function verifyReopenedKeyValues(metadata, specifications, workbookName) {
  for (const specification of specifications) {
    const sheetMetadata = metadata.sheets[specification.name];
    if (sheetMetadata.row_count !== specification.rows.length) {
      throw new Error(
        `row-count verification failed for ${workbookName}/${specification.name}`,
      );
    }
    const expected = expectedSampleRow(specification);
    const actual = metadata.sample_rows[specification.name];
    if (JSON.stringify(actual) !== JSON.stringify(expected)) {
      throw new Error(
        `key-value verification failed for ${workbookName}/${specification.name}: ` +
          `expected=${JSON.stringify(expected)} actual=${JSON.stringify(actual)}`,
      );
    }
  }
}


async function renderPreviews(workbook, workbookName, specifications, previewRoot) {
  const workbookDirectory = path.join(previewRoot, path.parse(workbookName).name);
  await fs.rm(workbookDirectory, { recursive: true, force: true });
  await fs.mkdir(workbookDirectory, { recursive: true });
  const previews = [];
  for (const specification of specifications) {
    const previewColumns = specification.columns.length;
    const previewRows = Math.min(12, Math.max(1, specification.rows.length + 1));
    const range = `A1:${columnName(previewColumns - 1)}${previewRows}`;
    const preview = await workbook.render({
      sheetName: specification.name,
      range,
      scale: 1,
      format: "png",
    });
    const destination = path.join(workbookDirectory, `${safeName(specification.name)}.png`);
    await fs.writeFile(destination, new Uint8Array(await preview.arrayBuffer()));
    previews.push(destination);
  }
  return previews;
}


async function build(request, resultPath) {
  await fs.mkdir(request.output_dir, { recursive: true });
  await fs.mkdir(request.preview_dir, { recursive: true });
  const workbookNames = [];
  const verification = {};
  for (let workbookIndex = 0; workbookIndex < request.workbooks.length; workbookIndex += 1) {
    const specification = request.workbooks[workbookIndex];
    console.error(`[excel] build ${specification.filename}: start`);
    const workbook = Workbook.create();
    for (let sheetIndex = 0; sheetIndex < specification.sheets.length; sheetIndex += 1) {
      console.error(
        `[excel] build ${specification.filename}/${specification.sheets[sheetIndex].name}: write`,
      );
      writeSheet(workbook, workbookIndex, sheetIndex, specification.sheets[sheetIndex]);
    }

    const finalPath = path.join(request.output_dir, specification.filename);
    const temporaryPath = path.join(
      request.output_dir,
      `${path.parse(specification.filename).name}.tmp.xlsx`,
    );
    try {
      console.error(`[excel] build ${specification.filename}: export`);
      const blob = await SpreadsheetFile.exportXlsx(workbook);
      await blob.save(temporaryPath);
      console.error(`[excel] build ${specification.filename}: reopen`);
      const reopened = await SpreadsheetFile.importXlsx(await FileBlob.load(temporaryPath));
      console.error(`[excel] build ${specification.filename}: inspect`);
      const metadata = await inspectWorkbook(
        reopened,
        specification.sheets.map((sheet) => sheet.name),
        specification.sheets,
      );
      verifyReopenedKeyValues(metadata, specification.sheets, specification.filename);
      if (metadata.formula_error_count !== 0) {
        throw new Error(`formula errors found in ${specification.filename}`);
      }
      console.error(`[excel] build ${specification.filename}: previews`);
      metadata.preview_paths = await renderPreviews(
        reopened,
        specification.filename,
        specification.sheets,
        request.preview_dir,
      );
      metadata.preview_column_counts = Object.fromEntries(
        specification.sheets.map((sheet) => [sheet.name, sheet.columns.length]),
      );
      await fs.rename(temporaryPath, finalPath);
      console.error(`[excel] build ${specification.filename}: complete`);
      workbookNames.push(specification.filename);
      verification[specification.filename] = metadata;
    } finally {
      await cleanupTemporaryArtifacts(temporaryPath);
    }
  }
  await writeJson(path.join(request.preview_dir, "verification.json"), verification);
  await writeJson(resultPath, { workbook_names: workbookNames, workbooks: verification });
}


async function inspect(request, resultPath) {
  const workbooks = {};
  for (const filename of request.paths) {
    const workbook = await SpreadsheetFile.importXlsx(await FileBlob.load(filename));
    workbooks[path.basename(filename)] = await inspectWorkbook(workbook);
  }
  await writeJson(resultPath, { workbooks });
}


async function smoke(resultPath) {
  const workbook = Workbook.create();
  const sheet = workbook.worksheets.add("smoke");
  sheet.getRange("A1:B2").values = [["label", "value"], ["ok", 1]];
  const exported = await SpreadsheetFile.exportXlsx(workbook);
  const temporary = path.join(process.cwd(), "artifact-tool-smoke.xlsx");
  try {
    await exported.save(temporary);
    const reopened = await SpreadsheetFile.importXlsx(await FileBlob.load(temporary));
    const values = reopened.worksheets.getItem("smoke").getRange("A1:B2").values;
    if (values?.[1]?.[0] !== "ok" || values?.[1]?.[1] !== 1) {
      throw new Error("artifact-tool smoke values did not survive reopen");
    }
    await writeJson(resultPath, { status: "ok", sheet_names: ["smoke"] });
  } finally {
    await fs.rm(temporary, { force: true });
  }
}


async function main() {
  const [mode, requestPath, resultPath] = process.argv.slice(2);
  if (!mode || !requestPath || !resultPath) {
    throw new Error("usage: excel_builder.mjs MODE REQUEST_JSON RESULT_JSON");
  }
  JSON.parse(await fs.readFile(requestPath, "utf8"));
  if (mode === "smoke") {
    await smoke(resultPath);
    return;
  }
  const request = JSON.parse(await fs.readFile(requestPath, "utf8"));
  if (mode === "build") {
    await build(request, resultPath);
    return;
  }
  if (mode === "inspect") {
    await inspect(request, resultPath);
    return;
  }
  throw new Error(`unsupported mode: ${mode}`);
}


await main();
