const fs = require("node:fs");
const path = require("node:path");
const { createRequire } = require("node:module");
const { createHash } = require("node:crypto");

const testNames = new Set(["it", "test"]);
const suiteNames = new Set(["describe", "suite"]);
const modifiers = new Set(["only", "skip", "todo", "fails", "concurrent", "sequential"]);
const factories = new Set(["each", "for", "skipIf", "runIf"]);

function digest(value) {
  return createHash("sha256").update(JSON.stringify(value)).digest("hex");
}

function analyze(ts, file, text) {
  const source = ts.createSourceFile(file, text, ts.ScriptTarget.Latest, true);
  if (source.parseDiagnostics.length) return { error: "invalid JavaScript or TypeScript syntax" };
  const names = new Map([...testNames, ...suiteNames].map(name => [name, name]));
  const namespaces = new Set();
  for (const statement of source.statements) {
    if (ts.isImportDeclaration(statement) && statement.importClause) {
      const imported = statement.importClause.namedBindings;
      const vitest = statement.moduleSpecifier.text === "vitest";
      if (statement.importClause.name) names.delete(statement.importClause.name.text);
      if (imported && ts.isNamespaceImport(imported)) {
        names.delete(imported.name.text);
        if (vitest) namespaces.add(imported.name.text);
      } else if (imported && ts.isNamedImports(imported)) {
        for (const binding of imported.elements) {
          const original = (binding.propertyName || binding.name).text;
          if (vitest && (testNames.has(original) || suiteNames.has(original))) names.set(binding.name.text, original);
          else names.delete(binding.name.text);
        }
      }
    } else if (ts.isFunctionDeclaration(statement) || ts.isClassDeclaration(statement)) {
      if (statement.name) names.delete(statement.name.text);
    } else if (ts.isVariableStatement(statement)) {
      for (const declaration of statement.declarationList.declarations) {
        if (ts.isIdentifier(declaration.name)) names.delete(declaration.name.text);
      }
    }
  }

  const optionalSemicolon = new Set([
    ts.SyntaxKind.ExpressionStatement, ts.SyntaxKind.VariableStatement, ts.SyntaxKind.ReturnStatement,
    ts.SyntaxKind.ThrowStatement, ts.SyntaxKind.BreakStatement, ts.SyntaxKind.ContinueStatement,
  ]);
  function shape(node) {
    const children = node.getChildren(source).filter(child =>
      child.kind !== ts.SyntaxKind.JSDocComment
      && !(optionalSemicolon.has(node.kind) && child.kind === ts.SyntaxKind.SemicolonToken));
    if (node.kind === ts.SyntaxKind.SyntaxList && children.length >= 2) {
      const last = children[children.length - 1].kind;
      const preceding = children[children.length - 2].kind;
      if (last === ts.SyntaxKind.CommaToken
          && preceding !== ts.SyntaxKind.CommaToken
          && preceding !== ts.SyntaxKind.OmittedExpression) children.pop();
    }
    if (children.length) return [node.kind, children.map(shape)];
    return [node.kind, typeof node.text === "string" ? node.text : node.getText(source)];
  }

  function identify(expression) {
    if (ts.isIdentifier(expression)) {
      const name = names.get(expression.text);
      return name ? { name, flags: [], values: [] } : null;
    }
    if (ts.isPropertyAccessExpression(expression)) {
      const member = expression.name.text;
      const receiver = expression.expression;
      if (ts.isIdentifier(receiver) && namespaces.has(receiver.text)) {
        return testNames.has(member) || suiteNames.has(member)
          ? { name: member, flags: [], values: [] } : null;
      }
      const api = identify(receiver);
      if (!api || api.unsupported) return api;
      if (modifiers.has(member)) return { ...api, flags: [...api.flags, member] };
      if (factories.has(member)) return { ...api, factory: member };
      return { ...api, unsupported: true };
    }
    if (ts.isCallExpression(expression) || ts.isTaggedTemplateExpression(expression)) {
      const tagged = ts.isTaggedTemplateExpression(expression);
      const api = identify(tagged ? expression.tag : expression.expression);
      if (!api || api.unsupported) return api;
      if (!api.factory) return { ...api, unsupported: true };
      const { factory, ...rest } = api;
      const values = (tagged ? [expression.template] : expression.arguments).map(shape);
      return factory === "each" || factory === "for"
        ? { ...rest, values: [...rest.values, values] }
        : { ...rest, flags: [...rest.flags, [factory, values]] };
    }
    return null;
  }

  const cases = [];
  const seen = new Map();
  let unresolved = false;
  function collect(node, scopes, flags, values) {
    if (ts.isCallExpression(node)) {
      const api = identify(node.expression);
      if (api) {
        const [title, handler, ...rest] = node.arguments;
        if (api.unsupported || api.factory || !title || !ts.isStringLiteralLike(title)) {
          unresolved = true;
          return;
        }
        const nextScopes = [...scopes, title.text];
        const nextFlags = [...flags, ...api.flags];
        const nextValues = [...values, ...api.values];
        if (suiteNames.has(api.name)) {
          if (handler && (ts.isArrowFunction(handler) || ts.isFunctionExpression(handler))) {
            collect(handler.body, nextScopes, nextFlags, nextValues);
          } else {
            unresolved = true;
          }
        } else if (api.flags.includes("todo") || !handler) {
          unresolved = true;
        } else {
          const name = JSON.stringify(nextScopes);
          const occurrence = (seen.get(name) || 0) + 1;
          seen.set(name, occurrence);
          const behavior = [nextFlags, shape(handler), rest.map(shape)];
          const key = digest(behavior);
          const start = source.getLineAndCharacterOfPosition(node.getStart(source)).line + 1;
          cases.push({name: occurrence === 1 ? name : name + "#" + occurrence,
            start, text: node.getText(source), key, raw: digest([key, nextValues])});
        }
        return;
      }
    }
    if (!ts.isFunctionLike(node)) ts.forEachChild(node, child => collect(child, scopes, flags, values));
  }
  collect(source, [], [], []);
  return { cases, unresolved, moduleKey: digest(shape(source)) };
}

const { repo, files } = JSON.parse(fs.readFileSync(0, "utf8"));
const results = files.map(({file, text}) => {
  let ts;
  try {
    ts = createRequire(path.resolve(repo, file))("typescript");
  } catch {
    return { error: "TypeScript parser not available; install typescript in the package or set NODE_PATH" };
  }
  try {
    return analyze(ts, file, text);
  } catch {
    return { error: "TypeScript parser could not analyze this test file" };
  }
});
process.stdout.write(JSON.stringify(results));
