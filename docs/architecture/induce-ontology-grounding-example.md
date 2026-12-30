# 用客户表演示 COA Ontology Induction 与 Grounding

本文是 [Induce Ontology 技术分析报告](induce-ontology-grounding-analysis.md)的配套示例，基于当前代码的默认结构化 `table_to_ontology` 策略。下面的数据库、分数、LLM 回答和输出片段均为**假设示例，不是实际运行记录**；它们用于说明代码分支，实际结果取决于元数据、加载的本体、模型、索引与审核。

## 1. 输入：一张客户表

假设数据源的 Catalog 中有下表，并带有表描述“已向本公司下单的个人客户”：

```sql
CREATE TABLE customer (
    customer_id VARCHAR(36) PRIMARY KEY,
    name        VARCHAR(200),
    email       VARCHAR(320)
);
```

这里将 `customer` 限定为**个人客户**；如果表同时包含企业客户，则对齐到 `schema:Person` 很可能不合适。诱导输入主要是 Catalog 中的表名、列名、类型、描述和约束；以下示例不依赖表中实际数据。

假设输出前缀为 `https://example.com/retail#`，其简称为 `ind:`，默认阈值为 `0.80`，且没有命中已有 accepted proposal 的结构指纹捷径。为使例子聚焦，表中没有外键，列名也没有命名冲突。四次运行均独立比较，或者在不触发重复检测的隔离环境中进行；否则代码可能直接返回已有 proposal，而不是重新匹配。

```mermaid
flowchart LR
    DB[customer 表及 Catalog 元数据] --> EX[提取表级与列级概念]
    EX --> EMB[生成 embedding]
    EMB --> G[按所选本体池匹配]
    G --> OWL[构造 OWL proposal]
    OWL --> R2[R2RML 将表和列映射到 RDF]
    R2 --> REVIEW[审核 proposal]
```

表级概念决定客户类与外部类的关系；列级概念另行匹配外部属性。生成的 proposal、R2RML 映射和后续接受/发布不是同一个步骤。

## 2. 场景 A：不提供基础本体，从零构建

请求中不传本体，或本体列表为空。例如以下是必要字段的示意，不含 namespace 查询参数等其他调用信息：

```json
{
  "datasource_ids": ["crm-source"],
  "ontology_uri_prefix": "https://example.com/retail#",
  "grounding_ontology_ids": [],
  "grounding_mode": "STANDARD"
}
```

将 `grounding_mode` 改为 `ENHANCED` 即是同一场景的另一种模式。**两种模式均无类或属性候选**：这里的“从零”指这次不引用已选基础本体，不意味着不生成 embedding，或本体将自动覆盖完整业务语义。

| 步骤 | Standard | Enhanced |
|---|---|---|
| 1. 解析本体池 | 空列表 → 有效池为空 | 相同 |
| 2. 抽取概念 | 表概念 `customer`，列概念 `customer_id`、`name`、`email` | 相同 |
| 3. 类匹配 | 空池直接返回无候选，表结果为 `novel` | 相同；无候选，不调用 LLM 重排 |
| 4. 属性匹配 | 空池不进行全局回退，列无外部属性候选 | 相同 |
| 5. 构图 | 生成本地类和属性；无外部 Grounding 公理 | 相同 |

因此，这个场景中两种模式的**匹配结论相同**。代码路径仍会进行概念 embedding 等工作；不能把“无 LLM 重排”理解为“无模型费用”。[候选范围](../../packages/ontology-engine/src/coa_ontology/inducer/services/grounding.py#L875) [列匹配范围](../../packages/ontology-engine/src/coa_ontology/inducer/services/pipeline.py#L269)

### 场景 A：本体结果

下面是为便于阅读而截取的 Turtle **核心片段**，不是完整序列化文件。`owl:hasKey` 和主键基数限制依赖 Catalog 确实提供对应约束；代码还可能输出描述、约束及其他注解。

```turtle
@prefix ind:  <https://example.com/retail#> .
@prefix owl:  <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix xsd:  <http://www.w3.org/2001/XMLSchema#> .

ind:Customer a owl:Class ;
    rdfs:label "customer" ;
    owl:hasKey ( ind:customer_customerId ) .

ind:customer_customerId a owl:DatatypeProperty ;
    rdfs:label "customer_id" ;
    rdfs:domain ind:Customer ;
    rdfs:range xsd:string .

ind:customer_name a owl:DatatypeProperty ;
    rdfs:label "name" ;
    rdfs:domain ind:Customer ;
    rdfs:range xsd:string .

ind:customer_email a owl:DatatypeProperty ;
    rdfs:label "email" ;
    rdfs:domain ind:Customer ;
    rdfs:range xsd:string .
```

即使没有基础本体，生成物仍是 OWL/RDF 词汇及本地类和属性；“novel”是**相对本次选定 Grounding 池**的判断，不能证明互联网上不存在客户概念。OWL、RDFS、XSD 等基础技术词汇仍被使用。[建图代码](../../packages/ontology-engine/src/coa_ontology/inducer/strategies/table_to_ontology.py#L355)

## 3. 场景 B：提供一份 Schema.org 核心小本体

假设管理员已经在当前 namespace 导入并完成索引一份人工裁剪的小本体，注册为 `https://example.com/ontology/schema-core`。其概念 URI 保留 Schema.org 命名空间，至少包含以下实体及可供嵌入的标签、定义：

| 类或属性 | 简化含义 | 本例中的潜在用途 |
|---|---|---|
| `schema:Thing` | 可识别的事物 | 通用类候选 |
| `schema:Person` | 人 | 个人客户的潜在上位类 |
| `schema:Organization` | 组织 | 对照候选；不适合本例的个人客户 |
| `schema:identifier` | 标识符 | `customer_id` 的潜在候选 |
| `schema:name` | 名称 | `name` 的潜在候选 |
| `schema:email` | 电子邮件地址 | `email` 的潜在候选 |

这是一份为示例整理的**Schema.org 词汇子集**，不是在声称这段简化定义等同于 Schema.org 的完整发布物。实际导入内容、属性是否被建立索引，以及检索文本都会影响结果。[Schema.org Person](https://schema.org/Person)；该链接仅供词汇导航，本文未从远程加载本体。

请求将上述**注册本体 URI**作为 Grounding 池；它与其中实体的 `https://schema.org/` 命名空间不是同一概念。以下 JSON 仅演示范围和模式：

```json
{
  "datasource_ids": ["crm-source"],
  "ontology_uri_prefix": "https://example.com/retail#",
  "grounding_ontology_ids": ["https://example.com/ontology/schema-core"],
  "confidence_threshold": 0.8,
  "grounding_mode": "STANDARD"
}
```

解析器确认这份本体已在 namespace 注册且 embedding 索引非空；否则该选择可能被跳过。选择一份本体不保证其中每个类或属性都可检索到。[本体池解析](../../packages/ontology-engine/src/coa_ontology/induce_catalog.py#L580)

### 3.1 Standard：向量分数驱动的匹配

1. **抽取与嵌入。** 从表名、描述和列元数据构造源概念并生成 embedding。
2. **召回类候选。** 假设向量索引返回下表；它们是为了说明分支人为设置的分数，不是 Schema.org 或 COA 的固定分数。

   | 候选 | 假设相似度 |
   |---|---:|
   | `schema:Person` | 0.88 |
   | `schema:Organization` | 0.71 |
   | `schema:Thing` | 0.62 |

3. **检查名称。** 源表名 `customer` 与这三个候选的 local name 均不相同，因而不走唯一同名快捷分支。
4. **判定表级结果。** 最高分为 0.88；假设召回分布没有触发平坦保护。它低于 0.95、高于默认阈值 0.80，分类为 `high_confidence`，目标为 `schema:Person`，关系为 `closeMatch`。此步骤不调用 Grounding LLM。
5. **列级匹配。** 假设 `name → schema:name` 的属性分数为 0.96、`email → schema:email` 为 0.93，分别被列级规则分类为 `exact` 和 `high_confidence`；`customer_id → schema:identifier` 分数只有 0.48，为 `novel`。列级阈值按其独立的 `_classify` 处理，不套用前面表级分档表。列先在表匹配的本体中搜索；需要时再在所选本体池中搜索。[列级匹配](../../packages/ontology-engine/src/coa_ontology/inducer/services/pipeline.py#L350)
6. **生成 proposal。** 保留本地 `ind:Customer`，为类和被接受的属性加入对齐关系。

示意表级结果：

```text
source_table: customer
matched_class_uri: https://schema.org/Person
match_type: high_confidence
relationship: closeMatch
similarity: 0.88
```

### 3.2 Enhanced：候选召回加 LLM 语义核验

1. **抽取、嵌入及召回。** 假设产生与上面相同的三个类候选，且名称检查同样没有同名候选。
2. **LLM 重排。** 系统把表名、个人客户描述、列信息和候选类信息传给 LLM。假设 LLM 返回：

   ```json
   {
     "choice": "https://schema.org/Person",
     "relationship": "closeMatch",
     "confidence": 0.74,
     "reason": "The table represents people in the customer role."
   }
   ```

3. **判定表级结果。** 假设召回分布不触发平坦保护。Enhanced 使用固定分档：0.74 落在 `[0.65, 0.85)`，所以结果为 `high_confidence`。**0.74 是假设的 LLM 置信度，不是 Standard 中的 0.88 向量相似度，二者不可直接比较。**
4. **列级匹配。** 如向量索引与输入相同，列仍走独立的属性匹配流程，不因 Enhanced 而对每列发一次重排 LLM。为便于对比，假设列结果与 Standard 相同。
5. **生成 proposal。** 本例表级和列级分类相同，因此核心公理与 Standard 相同，但记录的表级置信度不同。

即使候选中存在名称完全相同的类，Enhanced 也会把候选交给 LLM 判断领域含义；有候选时并不只对“已经判为 ambiguous”的情况调用 LLM。LLM 也可能返回 `NONE` 或给出不同分数，本例的 0.74 不是保证值。[表级匹配](../../packages/ontology-engine/src/coa_ontology/inducer/services/grounding.py#L594)

### 3.3 场景 B：两种模式的本体结果

在上述**假设的匹配结果**下，两种模式生成的核心关系相同，区别是 `ind:matchConfidence` 的值。以下以 Standard 的 0.88 为例，仅列出与场景 A 的类和属性声明相比新增的公理：

```turtle
@prefix ind:    <https://example.com/retail#> .
@prefix schema: <https://schema.org/> .
@prefix owl:    <http://www.w3.org/2002/07/owl#> .
@prefix rdfs:   <http://www.w3.org/2000/01/rdf-schema#> .
@prefix skos:   <http://www.w3.org/2004/02/skos/core#> .
@prefix xsd:    <http://www.w3.org/2001/XMLSchema#> .

ind:Customer rdfs:subClassOf schema:Person ;
    skos:closeMatch schema:Person ;
    ind:matchConfidence "0.88"^^xsd:float .

ind:customer_name owl:equivalentProperty schema:name ;
    ind:matchConfidence "0.96"^^xsd:float .

ind:customer_email owl:equivalentProperty schema:email ;
    ind:matchConfidence "0.93"^^xsd:float .
```

Enhanced 假设结果中，`ind:Customer` 的 `ind:matchConfidence` 是 `"0.74"^^xsd:float`；列级置信度在本例中保持不变。`customer_id` 没有达到列级接受条件，所以本例不产生指向 `schema:identifier` 的 `owl:equivalentProperty`。实际序列化格式或小数展示可能不同。

代码对列级 `exact` 或 `high_confidence` 匹配均生成 `owl:equivalentProperty`；这比“看起来相似”具有更强的语义，应审核业务定义与适用范围。结构化代码为表级 `exact` / `high_confidence` 添加 `rdfs:subClassOf` 和对应 SKOS 链接，不会仅因使用了外部词汇就自动替换本地类或声明 `owl:imports`。[类及属性公理](../../packages/ontology-engine/src/coa_ontology/inducer/strategies/table_to_ontology.py#L494)

```mermaid
flowchart LR
    DB[customer 表] --> LC[ind:Customer]
    DB --> LP[ind:customer_name / customer_email]
    LC -->|subClassOf 和 closeMatch| SC[schema:Person]
    LP -->|equivalentProperty| SP[schema:name / schema:email]
    DB --> RM[R2RML 映射]
    RM --> LC
    RM --> LP
```

### 3.4 Enhanced 可能给出不同结论

假设表描述实际上是“个人及企业客户”，LLM 看到了该信息，认为 `schema:Person` 不足以覆盖整张表并选择 `NONE`。此时表级结果为 `novel`，不会生成上例的 `ind:Customer rdfs:subClassOf schema:Person` 或 `skos:closeMatch`。Standard 仍可能因为 0.88 的向量分而接受 `schema:Person`，说明两种模式在语义核验上可能产生不同结果。

这里的 `NONE` 是**LLM 对该表的弃权结果**，不是请求的 `grounding_mode=NONE`。即使表级弃权，列级属性仍独立执行、仍可能匹配所选本体中的属性；表级 novel 不代表所有列也必然 novel。最终能否正确处理混合客户应结合真实数据建模与人工审核，不能保证 LLM 一定弃权。

## 4. 汇总与实施检查

| 比较项 | 场景 A：空本体池 | 场景 B：Schema.org 核心子集 |
|---|---|---|
| 类候选 | 无 | 从已选且成功加载的本体召回 |
| Standard | 表级 novel，不调用重排 LLM | 本例 `schema:Person`，0.88，high confidence |
| Enhanced | 表级 novel，不调用重排 LLM | 本例 `schema:Person`，LLM 0.74，high confidence；也可能弃权 |
| 输出类 | 本地 `ind:Customer` | 仍生成 `ind:Customer`，接受匹配时再链接外部类 |
| 输出属性 | 本地属性 | 本地属性；接受属性匹配时可能添加 `owl:equivalentProperty` |
| 后续操作 | 审核并接受 proposal | 同样审核，尤其检查类、属性的语义对齐 |

进行真实验证时，先确认 namespace、核心本体 URI 与索引状态，再确认结构指纹未触发已有 proposal 重用；运行后检查表级候选、得分和理由，以及生成 Turtle 和 R2RML。样例中的分数、语言模型结论及 Turtle 均未经过真实服务验证。
