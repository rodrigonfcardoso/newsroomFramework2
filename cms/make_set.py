from django.db.models import Q


class SearchSyntaxError(ValueError):
    pass


def _tokenize(expression):
    tokens = []
    position = 0

    while position < len(expression):
        if expression[position].isspace():
            position += 1
            continue

        character = expression[position]
        if character in "()&|":
            tokens.append(character)
            position += 1
        elif character == '"':
            end = expression.find('"', position + 1)
            if end == -1:
                raise SearchSyntaxError("Aspas não fechadas na expressão.")
            term = expression[position + 1:end]
            if not term:
                raise SearchSyntaxError("A expressão contém um termo vazio.")
            tokens.append(term)
            position = end + 1
        else:
            end = position
            while end < len(expression) and not (
                expression[end].isspace() or expression[end] in '()&|"'
            ):
                end += 1
            tokens.append(expression[position:end])
            position = end

    return tokens


def parse_search_expression(expression, field_name, lookup):
    tokens = _tokenize(expression)
    if not tokens:
        raise SearchSyntaxError("A expressão de busca está vazia.")

    position = 0

    def parse_primary():
        nonlocal position
        if position >= len(tokens):
            raise SearchSyntaxError("Falta um termo na expressão.")

        token = tokens[position]
        if token == "(":
            position += 1
            result = parse_or()
            if position >= len(tokens) or tokens[position] != ")":
                raise SearchSyntaxError("Parêntese não fechado na expressão.")
            position += 1
            return result

        if token in {"&", "|", ")"}:
            raise SearchSyntaxError("Operador sem termo correspondente.")

        position += 1
        return Q(**{f"{field_name}__{lookup}": token})

    def parse_and():
        nonlocal position
        result = parse_primary()
        while position < len(tokens) and tokens[position] != ")":
            if tokens[position] == "|":
                break
            if tokens[position] == "&":
                position += 1
            result &= parse_primary()
        return result

    def parse_or():
        nonlocal position
        result = parse_and()
        while position < len(tokens) and tokens[position] == "|":
            position += 1
            result |= parse_and()
        return result

    query = parse_or()
    if position != len(tokens):
        raise SearchSyntaxError("A expressão contém operadores ou parênteses inválidos.")
    return query


def make_set(field_dict, queryset, lookup, accumulator=None):
    result = queryset.none() if accumulator is None else accumulator

    for field_name, expression in field_dict.items():
        if expression:
            query = parse_search_expression(expression, field_name, lookup)
            result = result | queryset.filter(query)

    return result.distinct()
